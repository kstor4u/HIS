###############################################################################
#        HEADWAY : CARTES OPENSTREETMAP AUTO-HÉBERGÉES (VM, Docker)            #
###############################################################################

# Architecture (2.64.0)
# ---------------------
#  - Une VM (MAPS_ID, défaut 113) : Elasticsearch (recherche d'adresses Pelias) exige un conteneur privilégié,
#    impossible proprement dans un CT non privilégié. Debian cloud-init + Docker + dagger (moteur de
#    construction de Headway, version lue dans dagger.json du dépôt).
#  - Dépôt Headway cloné dans /opt/headway (MAPS_REPO, MAPS_REF). Zone : MAPS_AREA (nom, ex. France) construite à
#    partir de l'extrait OSM MAPS_PBF_URL (Geofabrik), copié sous /opt/headway/<MAPS_AREA>.osm.pbf.
#  - La construction (plusieurs heures pour la France) tourne en service systemd dans la VM
#    (headway-build.service), lancé au premier démarrage SANS bloquer l'installateur.
#    Suivi : ./install.sh --run maps_status ; reconstruire avec un extrait à jour : ./install.sh --run maps_rebuild
#  - Interface web : port 8080 de la VM, publiée par SWAG sur https://<MAPS_SUBDOMAIN>.<DOMAIN>, avec limite de débit
#    par IP (MAPS_RATE requêtes/s) et protection MAPS_AUTH : auto (Authelia si ENABLE_AUTH, sinon mot de passe
#    nginx « basic ») | authelia | basic | none.
#  - La VM n'est PAS sauvegardée par vzdump par défaut (MAPS_BACKUP=false) : tout se reconstruit depuis OSM.

maps_auth_mode() {
    case "${MAPS_AUTH:-auto}" in
        auto) [[ "${ENABLE_AUTH:-false}" == "true" ]] && echo authelia || echo basic ;;
        authelia | basic | none) echo "$MAPS_AUTH" ;;
        *) echo basic ;;
    esac
}

maps_public_url() { printf 'https://%s' "$(sd_fqdns MAPS_SUBDOMAIN | awk '{print $1}')"; }
maps_basic_user() { printf '%s' "${MAPS_BASIC_USER:-${ADMIN_USER:-admin}}"; }

check_maps_config() {
    [[ "$MAPS_AREA" =~ ^[A-Za-z][A-Za-z0-9_-]{1,40}$ ]] || die "MAPS_AREA « ${MAPS_AREA} » invalide (lettres, chiffres, - et _, ex. France)."
    [[ "$MAPS_PBF_URL" =~ ^https://[^[:space:]\'\"]+\.osm\.pbf$ ]] || die "MAPS_PBF_URL doit être une adresse https://… se terminant par .osm.pbf."
    [[ "$MAPS_COUNTRIES" =~ ^[A-Z,]{2,}$ ]] || die "MAPS_COUNTRIES : codes pays ISO séparés par des virgules (ex. FR ou FR,BE)."
    [[ "$MAPS_BBOX" =~ ^-?[0-9.]+\ -?[0-9.]+\ -?[0-9.]+\ -?[0-9.]+$ ]] || die "MAPS_BBOX : « ouest sud est nord » en degrés (ex. -5.2 41.3 9.6 51.1)."
    [[ "$MAPS_RATE" =~ ^[0-9]+$ && "$MAPS_RATE" -ge 1 ]] || die "MAPS_RATE : nombre entier de requêtes par seconde (≥ 1)."
    [[ "$MAPS_REPO" =~ ^https://[^[:space:]\'\"]+$ && "$MAPS_REF" =~ ^[A-Za-z0-9._/-]+$ ]] || die "MAPS_REPO / MAPS_REF invalides."
    if [[ "$(maps_auth_mode)" == "authelia" && "${ENABLE_AUTH:-false}" != "true" ]]; then
        die "MAPS_AUTH=authelia exige ENABLE_AUTH (Authelia) ; sinon MAPS_AUTH=basic."
    fi
    if (( MAPS_MEMORY < 8192 )); then
        warn "MAPS_MEMORY=${MAPS_MEMORY} Mo : la construction (Elasticsearch, Valhalla) risque de manquer de mémoire ; 12288 conseillé."
    fi
    return 0
}

# Fichier de zone lu par le script de construction dans la VM.
maps_area_env() {
    printf 'MAPS_AREA=%q\nMAPS_PBF_URL=%q\nMAPS_COUNTRIES=%q\nMAPS_BBOX=%q\nMAPS_PUBLIC_URL=%q\nMAPS_REPO=%q\nMAPS_REF=%q\n' \
        "$MAPS_AREA" "$MAPS_PBF_URL" "$MAPS_COUNTRIES" "$MAPS_BBOX" "$(maps_public_url)" "$MAPS_REPO" "$MAPS_REF"
}

# Script de construction exécuté DANS la VM (headway-build.service).
maps_build_script() {
    cat <<'BUILD_EOF'
#!/usr/bin/env bash
# headway-build : télécharge l'extrait OSM, construit les données Headway et (re)démarre les services.
# Lancé par headway-build.service (systemctl start --no-block headway-build). Journal : journalctl -u headway-build
set -Eeuo pipefail
. /etc/headway/area.env
STATE=/var/lib/headway/state
REPO=/opt/headway
mkdir -p /var/lib/headway
trap 'echo "echec $(date -Is) (ligne $LINENO)" > "$STATE"' ERR
echo "preparation $(date -Is)" > "$STATE"

for _ in $(seq 1 60); do docker info > /dev/null 2>&1 && break; sleep 5; done
docker info > /dev/null

if [[ -d "$REPO/.git" ]]; then
    git -C "$REPO" fetch --depth 1 origin "$MAPS_REF" && git -C "$REPO" reset --hard FETCH_HEAD
else
    git clone --depth 1 --branch "$MAPS_REF" "$MAPS_REPO" "$REPO"
fi
cd "$REPO"

ver="$(jq -r '.engineVersion // empty' dagger.json)"; ver="${ver#v}"
[[ -n "$ver" ]] || { echo "Version de dagger introuvable dans dagger.json" >&2; exit 1; }
if ! dagger version 2> /dev/null | grep -q "v${ver}"; then
    curl -fsSL https://dl.dagger.io/dagger/install.sh | BIN_DIR=/usr/local/bin DAGGER_VERSION="$ver" sh
fi

echo "telechargement $(date -Is)" > "$STATE"
pbf="${REPO}/${MAPS_AREA}.osm.pbf"
curl -fL --retry 5 --retry-delay 30 -o "${pbf}.part" "$MAPS_PBF_URL"
mv -f "${pbf}.part" "$pbf"

mkdir -p "builds/${MAPS_AREA}"
tag="$(printf '%s' "$MAPS_AREA" | tr 'A-Z_' 'a-z-')-local"
cat > "builds/${MAPS_AREA}/.env" <<ENV
HEADWAY_AREA=${MAPS_AREA}
HEADWAY_AREA_TAG=${tag}
HEADWAY_COUNTRIES="${MAPS_COUNTRIES}"
HEADWAY_PUBLIC_URL=${MAPS_PUBLIC_URL}
HEADWAY_BBOX="${MAPS_BBOX}"
ENV

echo "construction $(date -Is)" > "$STATE"
bin/build "builds/${MAPS_AREA}"

echo "demarrage $(date -Is)" > "$STATE"
if docker compose ls -q 2> /dev/null | grep -q .; then
    bin/reset-services "builds/${MAPS_AREA}"
else
    bin/start-services --no-follow-logs "builds/${MAPS_AREA}"
fi

for _ in $(seq 1 120); do
    curl -fsS -o /dev/null http://127.0.0.1:8080/ && break
    sleep 10
done
curl -fsS -o /dev/null http://127.0.0.1:8080/
docker image prune -f > /dev/null 2>&1 || true
echo "pret $(date -Is)" > "$STATE"
BUILD_EOF
}

create_maps_cloud_init() {

    info "Création du cloud-init MAPS (Headway)..."

    local SNIPPET="/var/lib/vz/snippets/maps-${MAPS_ID}.yaml"
    local env_b64 build_b64
    env_b64="$(maps_area_env | base64 -w0)"
    build_b64="$(maps_build_script | base64 -w0)"

    cat > "$SNIPPET" <<EOF
#cloud-config

hostname: ${MAPS_HOSTNAME}
manage_etc_hosts: true

users:
  - name: root
    lock_passwd: false
    passwd: ${ROOT_PASSWORD_HASH}

package_update: true

packages:
  - qemu-guest-agent
  - ca-certificates
  - curl
  - git
  - jq
  - gnupg

write_files:
  - path: /etc/headway/area.env
    permissions: '0644'
    encoding: b64
    content: ${env_b64}
  - path: /usr/local/sbin/headway-build
    permissions: '0755'
    encoding: b64
    content: ${build_b64}
  - path: /etc/systemd/system/headway-build.service
    permissions: '0644'
    content: |
      [Unit]
      Description=Headway : construction des données de la carte et démarrage des services
      After=docker.service network-online.target
      Wants=network-online.target
      Requires=docker.service

      [Service]
      Type=oneshot
      ExecStart=/usr/local/sbin/headway-build
      TimeoutStartSec=infinity
  - path: /usr/local/sbin/maps-firstboot.sh
    permissions: '0755'
    content: |
      #!/usr/bin/env bash
      set -Eeuo pipefail
      export DEBIAN_FRONTEND=noninteractive
      systemctl enable --now qemu-guest-agent || true
      install -m 0755 -d /etc/apt/keyrings
      curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
      chmod a+r /etc/apt/keyrings/docker.asc
      . /etc/os-release
      printf 'Types: deb\nURIs: https://download.docker.com/linux/debian\nSuites: %s\nComponents: stable\nSigned-By: /etc/apt/keyrings/docker.asc\n' "\$VERSION_CODENAME" > /etc/apt/sources.list.d/docker.sources
      apt-get update
      apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
      printf '{\n  "log-driver": "json-file",\n  "log-opts": {"max-size": "10m", "max-file": "3"}\n}\n' > /etc/docker/daemon.json
      systemctl restart docker
      systemctl daemon-reload
      systemctl start --no-block headway-build.service

runcmd:
  - [bash, /usr/local/sbin/maps-firstboot.sh]
EOF

    chmod 600 "$SNIPPET"
}

maps_vm_ok() { qm status "$MAPS_ID" > /dev/null 2>&1 && [[ "$(qm config "$MAPS_ID" 2> /dev/null | awk '/^name:/ {print $2}')" == "$MAPS_HOSTNAME" ]]; }

create_maps_vm() {

    check_maps_config

    if qm status "$MAPS_ID" > /dev/null 2>&1; then
        if maps_vm_ok; then
            info "MAPS : la VM ${MAPS_ID} existe déjà (zone ${MAPS_AREA}). Reconstruction : ./install.sh --run maps_rebuild"
        else
            warn "VM ${MAPS_ID} existe déjà mais ne s'appelle pas ${MAPS_HOSTNAME} : création MAPS ignorée (MAPS_ID ?)."
        fi
        return 0
    fi

    local st="${MAPS_STORAGE:-$GUEST_STORAGE}"
    pvesm status --storage "$st" > /dev/null 2>&1 || die "MAPS_STORAGE : le storage « ${st} » n'existe pas."

    create_maps_cloud_init

    # Disque sur MAPS_STORAGE (vide = GUEST_STORAGE). Elasticsearch préfère un SSD.
    GUEST_STORAGE="$st" VM_EXTRA_DISK="" VM_CPU_TYPE="host" create_cloud_vm \
        "$MAPS_ID" \
        "$MAPS_HOSTNAME" \
        "$MAPS_CORES" \
        "$MAPS_MEMORY" \
        "$MAPS_DISK" \
        "$MAPS_IP" \
        "$MAPS_GATEWAY" \
        "maps-${MAPS_ID}.yaml"

    if wait_for_qemu_agent "$MAPS_ID"; then
        wait_for_cloud_init "$MAPS_ID" || warn "MAPS : cloud-init n'a pas fini dans le délai (Docker en cours d'installation ?)."
    else
        warn "MAPS : l'agent QEMU ne répond pas encore ; la construction démarrera quand même au premier démarrage."
    fi

    info "MAPS : construction de la carte ${MAPS_AREA} lancée dans la VM ${MAPS_ID} (plusieurs heures). Suivi : ./install.sh --run maps_status"
}

reconfigure_maps() {
    info "MAPS : mode run, rien à recréer (zone ${MAPS_AREA}). Après un changement de zone ou pour un extrait à jour : ./install.sh --run maps_rebuild"
    qm status "$MAPS_ID" 2> /dev/null | grep -q running || qm start "$MAPS_ID" > /dev/null 2>&1 || true
}

# Exécute une commande dans la VM (agent QEMU) et affiche sa sortie.
maps_exec() {
    maps_vm_ok || die "MAPS : VM ${MAPS_ID} (${MAPS_HOSTNAME}) absente."
    qm guest exec "$MAPS_ID" --timeout 120 -- bash -c "$1" 2> /dev/null | jq -r '."out-data" // empty, ."err-data" // empty'
}

maps_status() {
    info "MAPS : état de la construction (VM ${MAPS_ID}, zone ${MAPS_AREA}) :"
    maps_exec 'cat /var/lib/headway/state 2>/dev/null || echo "pas encore commencée"; echo; systemctl is-active headway-build; df -h / | tail -n1; echo; journalctl -u headway-build --no-pager -n 15; echo; docker ps --format "{{.Names}}  {{.Status}}" 2>/dev/null'
}

maps_logs() { maps_exec 'journalctl -u headway-build --no-pager -n 120'; }

# Réécrit la zone (variables MAPS_*) dans la VM puis relance la construction (extrait OSM retéléchargé).
maps_rebuild() {
    check_maps_config
    maps_vm_ok || die "MAPS : VM ${MAPS_ID} absente."
    local b64
    b64="$(maps_area_env | base64 -w0)"
    maps_exec "printf '%s' '${b64}' | base64 -d > /etc/headway/area.env" > /dev/null
    b64="$(maps_build_script | base64 -w0)"
    maps_exec "printf '%s' '${b64}' | base64 -d > /usr/local/sbin/headway-build && chmod 755 /usr/local/sbin/headway-build" > /dev/null
    maps_exec 'systemctl is-active -q headway-build && echo "Construction déjà en cours." || { systemctl start --no-block headway-build; echo "Construction relancée."; }'
    info "MAPS : suivi avec ./install.sh --run maps_status (la carte actuelle reste servie jusqu'au redémarrage final)."
}

# --- SWAG ---

swag_maps_conf() {
    local mode auth_srv="" auth_loc=""
    mode="$(maps_auth_mode)"
    case "$mode" in
        authelia)
            auth_srv="    include /config/nginx/homelab-authelia-server.conf;"
            auth_loc="        include /config/nginx/homelab-authelia-location.conf;" ;;
        basic)
            auth_loc="        auth_basic \"Cartes\";
        auth_basic_user_file /config/nginx/.htpasswd-maps;" ;;
    esac
    cat <<CONF
# Limite de débit par adresse IP (contexte http : ce fichier est inclus dans http {}).
limit_req_zone \$binary_remote_addr zone=homelab_maps:10m rate=${MAPS_RATE}r/s;

server {
    listen 443 ssl;
    listen [::]:443 ssl;

    server_name $(sd_fqdns MAPS_SUBDOMAIN);

    include /config/nginx/ssl.conf;

    client_max_body_size 1M;
${auth_srv}

    location / {
${auth_loc}
        limit_req zone=homelab_maps burst=$((MAPS_RATE * 10)) nodelay;
        limit_req_status 429;
        include /config/nginx/proxy.conf;
        include /config/nginx/resolver.conf;
        proxy_pass http://${MAPS_IP%%/*}:8080;
    }
}
CONF
}

# Mot de passe du mode basic (gardé dans le fichier des secrets). Appelé avant la configuration de SWAG.
generate_maps_secrets() {
    [[ "${ENABLE_MAPS:-false}" == "true" && "$(maps_auth_mode)" == "basic" ]] || return 0
    [[ -n "${MAPS_BASIC_PASSWORD:-}" ]] || MAPS_BASIC_PASSWORD="$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 20)"
    return 0
}

# Ligne htpasswd (apr1) du compte des cartes, pour MAPS_AUTH=basic.
maps_htpasswd_line() {
    printf '%s:%s\n' "$(maps_basic_user)" "$(openssl passwd -apr1 "$MAPS_BASIC_PASSWORD")"
}

swag_maps_conf_blocks() {
    [[ "${ENABLE_MAPS:-false}" == "true" && -n "${MAPS_SUBDOMAIN:-}" ]] || return 0
    local out=""
    if [[ "$(maps_auth_mode)" == "basic" ]]; then
        if [[ -z "${MAPS_BASIC_PASSWORD:-}" ]]; then
            generate_maps_secrets
            secrets_persist     # appelé parfois dans un sous-shell : on écrit le fichier des secrets tout de suite
        fi
        out+="printf '%s\n' '$(maps_htpasswd_line)' > /opt/swag/config/nginx/.htpasswd-maps
chmod 644 /opt/swag/config/nginx/.htpasswd-maps

"
    fi
    out+="cat > /opt/swag/config/nginx/site-confs/${MAPS_SUBDOMAIN}.conf <<'CONF_EOF'
$(swag_maps_conf)
CONF_EOF

"
    printf '%s' "$out"
}
