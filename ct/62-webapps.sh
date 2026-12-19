###############################################################################
#        APPLIS WEB : UN CT NODE + MONGODB PAR SITE (Express, Vue...)         #
###############################################################################

# Une « appli web » = un site Node.js (Express, frontend Vue/React compilé...) avec SA base MongoDB,
# dans SON CT LXC (Docker : conteneurs « node » et « mongo »), publié en HTTPS par SWAG sous un ou
# plusieurs noms : un domaine à part (monsite.fr, www.monsite.fr) et/ou un sous-domaine de DOMAIN
# (blog.ipassed.fr). Le CT NODE historique (ENABLE_NODE, CT 107) n'est pas concerné.
#
# Fichier de réponses, section « webapps » (hors des groupes, comme « sites ») :
#   "webapps": {
#     "monsite": { "domaines": ["monsite.fr", "www.monsite.fr"], "id": 120 },
#     "blog":    { "domaines": ["blog.ipassed.fr"], "memoire": 1024 }
#   }
#   nom (clé)  : lettres minuscules, chiffres, tirets ; CT « web-<nom> ».
#   domaines   : noms publiés (certificat Let's Encrypt, nginx de SWAG). Un sous-domaine à UN niveau de DOMAIN
#                va dans SUBDOMAINS de SWAG (et dans la zone DNS générée) ; tout autre nom va dans EXTRA_DOMAINS.
#   id, ip     : CT et adresse (défaut : premier identifiant libre à partir de WEBAPP_ID_BASE, IP = réseau privé + id).
#   memoire, coeurs, disque : ressources (défauts WEBAPP_MEMORY, WEBAPP_CORES, WEBAPP_DISK).
#   base       : nom de la base MongoDB de l'application (défaut : le nom de l'appli, « - » remplacés par « _ »).
#
# Dans le CT : /opt/webapp/app (ton code : server.js + package.json, « npm install --omit=dev » puis
# « node server.js » au démarrage, écoute sur PORT=3000), /opt/webapp/mongo-data (base, disque du CT),
# /opt/webapp/.env (identifiants MongoDB, 0600). Variables fournies à l'appli : PORT, MONGO_HOST, MONGO_USER,
# MONGO_PASSWORD, MONGO_DB, MONGO_URL (chaîne de connexion complète).
#
# Un seul certificat SWAG couvre tous les noms : un nom dont le DNS ne pointe pas vers la box fait échouer
# l'émission (et le renouvellement) pour TOUS. D'où le contrôle DNS de --webapp-add (WEBAPP_DNS_CHECK).
#
# Commandes :
#   ./install.sh --webapps-status
#   ./install.sh --webapp-add <nom> <domaine[,domaine2...]> [mémoire_Mo] [--force]
#   ./install.sh --webapp-deploy <nom> <dossier>        (copie le dossier dans le CT, remplace l'appli, redémarre)
#   ./install.sh --webapp-remove <nom> [purge]          (sans purge : CT arrêté et conservé)
#   ./install.sh --run webapp_restart|webapp_logs <nom>
#   ./install.sh --run webapp_mongo_restore <nom> <archive.gz> [ancienne_base]

declare -ga WEBAPP_LIST=()
declare -gA WA_DOMAINS=() WA_ID=() WA_IP=() WA_MEM=() WA_CORES=() WA_DISK=() WA_DB=() WA_IDSET=()
WEBAPPS_LOADED=false
WEBAPP_DIR="/opt/webapp"

webapp_re_name='^[a-z]([a-z0-9-]{0,22}[a-z0-9])?$'
webapp_re_dom='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$'

# Charge la section « webapps » du fichier de réponses (sans effet si absente).
webapps_load() {

    [[ "$WEBAPPS_LOADED" != "true" ]] || return 0
    WEBAPPS_LOADED=true

    WEBAPP_LIST=(); WA_DOMAINS=(); WA_ID=(); WA_IP=(); WA_MEM=(); WA_CORES=(); WA_DISK=(); WA_DB=(); WA_IDSET=()

    [[ -f "${ANSWERS_FILE:-}" ]] && command -v jq > /dev/null 2>&1 || return 0

    local line n d id ip mem cores disk db
    while IFS= read -r line; do
        IFS=$'\x1f' read -r n d id ip mem cores disk db <<< "$line"
        n="${n,,}"
        [[ -n "$n" && -z "${WA_DOMAINS[$n]+x}" ]] || continue
        WEBAPP_LIST+=("$n")
        d="${d//,/ }"
        WA_DOMAINS["$n"]="$(tr ' ' '\n' <<< "${d,,}" | awk 'NF && !s[$0]++' | paste -sd' ' -)"
        WA_ID["$n"]="$id"; [[ -n "$id" ]] && WA_IDSET["$n"]=1
        WA_IP["$n"]="$ip"
        WA_MEM["$n"]="${mem:-$WEBAPP_MEMORY}"
        WA_CORES["$n"]="${cores:-$WEBAPP_CORES}"
        WA_DISK["$n"]="${disk:-$WEBAPP_DISK}"
        WA_DB["$n"]="${db:-${n//-/_}}"
    done < <(jq -r '
        (.webapps // {}) | if type == "object" then
            to_entries[]
            | (.value | if type == "object" then . else {} end) as $v
            | [ .key,
                (($v.domaines // []) | if type == "array" then join(" ") else tostring end),
                (($v.id // "") | tostring), ($v.ip // ""),
                (($v.memoire // "") | tostring), (($v.coeurs // "") | tostring),
                ($v.disque // ""), ($v.base // "") ] | join("\u001f")
        else empty end' "$ANSWERS_FILE" 2> /dev/null || true)

    # Identifiants manquants : premier libre à partir de WEBAPP_ID_BASE (figé dans le JSON à la création).
    local next="$WEBAPP_ID_BASE"
    for n in "${WEBAPP_LIST[@]}"; do
        [[ -z "${WA_ID[$n]}" ]] || continue
        while webapp_id_taken "$next"; do next=$((next + 1)); done
        WA_ID["$n"]="$next"
        next=$((next + 1))
    done

    for n in "${WEBAPP_LIST[@]}"; do
        [[ -n "${WA_IP[$n]}" ]] || WA_IP["$n"]="$(webapp_net_prefix).${WA_ID[$n]}/${PRIVATE_NET##*/}"
        [[ "${WA_IP[$n]}" == */* ]] || WA_IP["$n"]="${WA_IP[$n]}/${PRIVATE_NET##*/}"
    done
}

webapp_net_prefix() {
    local net="${PRIVATE_NET%/*}"
    printf '%s' "${net%.*}"
}

# Identifiant déjà pris : par un invité Proxmox qui n'est pas cette appli, par un service du script, ou par une autre appli.
webapp_id_taken() {
    local id="$1" n v
    for n in "${WEBAPP_LIST[@]}"; do [[ "${WA_ID[$n]:-}" == "$id" ]] && return 0; done
    for v in SWAG_ID DOCKER_ID FILES_ID WG_ID NODE_ID MAIL_ID DNS_ID MONITOR_ID XMRIG_ID AI_ID RESTORE_TEST_ID; do
        [[ "${!v:-}" == "$id" ]] && return 0
    done
    if command -v pct > /dev/null 2>&1; then
        pct status "$id" > /dev/null 2>&1 && return 0
        qm status "$id" > /dev/null 2>&1 && return 0
    fi
    return 1
}

webapp_require() {
    webapps_load
    [[ -n "${1:-}" ]] || die "Précise le nom de l'appli web (./install.sh --webapps-status)."
    [[ -n "${WA_DOMAINS[${1,,}]+x}" ]] || die "Appli web inconnue : ${1}. Déclarées : ${WEBAPP_LIST[*]:-(aucune)}"
}

webapp_hostname() { printf 'web-%s' "$1"; }

# Le CT existe et c'est bien celui de l'appli (même nom d'hôte).
webapp_ct_ok() {
    local n="$1" h
    pct status "${WA_ID[$n]}" > /dev/null 2>&1 || return 1
    h="$(pct config "${WA_ID[$n]}" 2>/dev/null | awk '/^hostname:/ {print $2}')"
    [[ "$h" == "$(webapp_hostname "$n")" ]]
}

# ------------------------------------------------------------------ noms publiés
# Noms relatifs à DOMAIN (sous-domaine à un niveau) : SUBDOMAINS de SWAG, zone DNS, réécritures AdGuard.
webapps_cert_hosts() {
    local n d
    webapps_load
    for n in "${WEBAPP_LIST[@]}"; do
        for d in ${WA_DOMAINS[$n]}; do
            [[ "$d" == *".${DOMAIN}" && "${d%.${DOMAIN}}" != *.* ]] && printf '%s\n' "${d%.${DOMAIN}}"
        done
    done
    return 0
}

# Autres noms (domaines à part, sous-domaines à plusieurs niveaux) : EXTRA_DOMAINS de SWAG.
webapps_extra_domains() {
    local n d
    webapps_load
    for n in "${WEBAPP_LIST[@]}"; do
        for d in ${WA_DOMAINS[$n]}; do
            [[ "$d" == *".${DOMAIN}" && "${d%.${DOMAIN}}" != *.* ]] || printf '%s\n' "$d"
        done
    done
    return 0
}

# « nom:id nom:id » des applis dont le CT existe (pour homelab-db-dump).
webapps_ids_list() {
    local n out=""
    webapps_load
    for n in "${WEBAPP_LIST[@]}"; do webapp_ct_ok "$n" && out+="${n}:${WA_ID[$n]} "; done
    printf '%s' "${out% }"
}

webapps_extra_domains_csv() {
    webapps_extra_domains | awk 'NF && !s[$0]++' | paste -sd, -
}

# Contrôles de cohérence (appelé par main et par les commandes).
validate_webapps() {

    local n d id
    local -A dom=() ids=() ips=() svc=()
    webapps_load
    (( ${#WEBAPP_LIST[@]} > 0 )) || return 0

    while IFS= read -r d; do [[ -n "$d" ]] && svc["$d"]=1; done < <(WEBAPPS_SKIP=true subdomain_hosts zone)

    for n in "${WEBAPP_LIST[@]}"; do
        [[ "$n" =~ $webapp_re_name ]] || die "Appli web « ${n} » : nom invalide (lettres minuscules, chiffres, tirets ; 24 caractères au plus)."
        [[ -n "${WA_DOMAINS[$n]}" ]] || die "Appli web ${n} : aucun domaine (clé « domaines »)."
        for d in ${WA_DOMAINS[$n]}; do
            [[ "$d" =~ $webapp_re_dom ]] || die "Appli web ${n} : nom de domaine invalide « ${d} »."
            [[ "$d" != "${DOMAIN,,}" ]] || die "Appli web ${n} : ${d} est le domaine principal du homelab (portail) ; utilise un sous-domaine."
            [[ -z "${dom[$d]+x}" ]] || die "Le nom ${d} est déclaré par deux applis web (${dom[$d]} et ${n})."
            dom["$d"]="$n"
            if [[ "$d" == *".${DOMAIN}" && -n "${svc[${d%.${DOMAIN}}]+x}" ]]; then
                die "Appli web ${n} : ${d} est déjà utilisé par un service du homelab (variables *_SUBDOMAIN)."
            fi
        done
        id="${WA_ID[$n]}"
        [[ "$id" =~ ^[0-9]+$ && "$id" -ge 100 ]] || die "Appli web ${n} : identifiant de CT invalide (${id})."
        [[ -z "${ids[$id]+x}" ]] || die "Applis web ${ids[$id]} et ${n} : même identifiant de CT (${id})."
        ids["$id"]="$n"
        [[ "${WA_IP[$n]}" =~ ^([0-9]{1,3}\.){3}([0-9]{1,3})/[0-9]{1,2}$ ]] || die "Appli web ${n} : adresse invalide (${WA_IP[$n]})."
        (( ${BASH_REMATCH[2]} >= 2 && ${BASH_REMATCH[2]} <= 254 )) \
            || die "Appli web ${n} : l'adresse ${WA_IP[$n]} sort du réseau (identifiant ${id} > 254 ?) ; fixe « ip » dans le fichier de réponses."
        [[ -z "${ips[${WA_IP[$n]%/*}]+x}" ]] || die "Applis web ${ips[${WA_IP[$n]%/*}]} et ${n} : même adresse (${WA_IP[$n]})."
        ips["${WA_IP[$n]%/*}"]="$n"
        webapp_ip_conflict "${WA_IP[$n]%/*}" && die "Appli web ${n} : l'adresse ${WA_IP[$n]%/*} est déjà celle d'un service du homelab ; fixe « ip »."
        [[ "${WA_MEM[$n]}" =~ ^[0-9]+$ && "${WA_CORES[$n]}" =~ ^[0-9]+$ && "${WA_DISK[$n]}" =~ ^[0-9]+G$ ]] \
            || die "Appli web ${n} : memoire/coeurs/disque invalides (${WA_MEM[$n]} / ${WA_CORES[$n]} / ${WA_DISK[$n]} ; disque en G, ex. 16G)."
        [[ "${WA_DB[$n]}" =~ ^[A-Za-z0-9_]+$ ]] || die "Appli web ${n} : nom de base invalide (${WA_DB[$n]})."
    done
    return 0
}

# IP utilisée par un service du script (variables *_IP).
webapp_ip_conflict() {
    local ip="$1" v
    for v in $(compgen -v | grep -E '_IP$'); do
        [[ "$v" == "LAN_IP" || "$v" == "HOST_IP" ]] && continue
        local val="${!v:-}"; [[ "${val%%/*}" == "$ip" ]] && return 0
    done
    [[ "$ip" == "$PRIVATE_GW" ]]
}

# ------------------------------------------------------------------ fichier de réponses
webapp_json_set() {   # nom json_objet (fusionné dans .webapps[nom]) ; vide = suppression
    local n="$1" obj="${2:-}" tmp
    [[ -f "${ANSWERS_FILE:-}" ]] || die "Pas de fichier de réponses : crée-le d'abord (./install.sh --init-answers)."
    answers_require_jq || die "jq est requis."
    tmp="$(mktemp)"
    if [[ -n "$obj" ]]; then
        jq --arg n "$n" --argjson o "$obj" '.webapps = ((.webapps // {}) | .[$n] = ((.[$n] // {}) + $o))' "$ANSWERS_FILE" > "$tmp"
    else
        jq --arg n "$n" '.webapps = ((.webapps // {}) | del(.[$n]))' "$ANSWERS_FILE" > "$tmp"
    fi || { rm -f "$tmp"; die "Mise à jour du fichier de réponses impossible."; }
    cp -a "$ANSWERS_FILE" "${ANSWERS_FILE}.bak-$(date +%Y%m%d-%H%M%S)"
    install -m 600 "$tmp" "$ANSWERS_FILE"
    rm -f "$tmp"
    WEBAPPS_LOADED=false
    webapps_load
}

# ------------------------------------------------------------------ DNS
# Les noms doivent pointer vers l'IP publique AVANT de les ajouter au certificat commun.
webapp_dns_check() {   # domaines...

    local pub d a aaaa bad=0 how

    pub="$(curl -s4 --max-time 10 https://api.ipify.org 2>/dev/null || true)"
    if [[ ! "$pub" =~ ^[0-9.]+$ ]]; then
        warn "DNS : IP publique inconnue (pas d'accès à api.ipify.org) : contrôle des enregistrements A ignoré."
        return 0
    fi

    for d in "$@"; do
        if command -v dig > /dev/null 2>&1; then
            how="résolveur public 1.1.1.1"
            a="$(dig +short A "$d" @1.1.1.1 2>/dev/null | grep -E '^[0-9.]+$' | sort -u | paste -sd' ' -)"
            aaaa="$(dig +short AAAA "$d" @1.1.1.1 2>/dev/null | grep ':' | paste -sd' ' -)"
        else
            how="résolveur de l'hôte"
            a="$(getent ahostsv4 "$d" 2>/dev/null | awk '{print $1}' | sort -u | paste -sd' ' -)"
            aaaa=""
        fi
        if [[ " $a " == *" $pub "* ]]; then
            info "DNS : ${d} -> ${a} (IP publique de la box : OK)."
        else
            warn "DNS : ${d} -> ${a:-aucun enregistrement A} (${how}) ; attendu : ${pub}."
            bad=1
        fi
        [[ -z "$aaaa" ]] || warn "DNS : ${d} a aussi un enregistrement AAAA (${aaaa}) : Let's Encrypt risque de passer par l'IPv6 et d'échouer. Supprime-le."
    done

    if (( bad )); then
        warn "Crée chez ton registraire un enregistrement A vers ${pub} pour chaque nom ci-dessus, attends la propagation, puis relance."
        warn "Un nom qui ne pointe pas vers la box fait échouer le certificat de TOUS les sites (certificat commun)."
        return 1
    fi
    return 0
}

# ------------------------------------------------------------------ création du CT
create_webapp_ct() {

    local n="${1,,}"
    webapp_require "$n"

    local id="${WA_ID[$n]}" ip="${WA_IP[$n]}"

    if pct status "$id" > /dev/null 2>&1; then
        webapp_ct_ok "$n" || die "Appli web ${n} : le CT ${id} existe déjà et n'est pas le sien (nom d'hôte attendu : $(webapp_hostname "$n")) ; fixe « id » dans le fichier de réponses."
        info "Appli web ${n} : CT ${id} déjà créé."
        return 0
    fi

    if [[ -z "${WA_IDSET[$n]+x}" && -f "${ANSWERS_FILE:-}" ]]; then
        webapp_json_set "$n" "{\"id\": ${id}}"     # identifiant figé : ne changera plus
    fi

    if ! grep -qw avx /proc/cpuinfo && [[ "$MONGO_IMAGE" != mongo:4* ]]; then
        warn "Le CPU de l'hôte n'annonce pas AVX : MongoDB 5+ ne démarrera pas. Mets MONGO_IMAGE=\"mongo:4.4\" dans le fichier de réponses."
    fi

    download_debian_lxc_template
    local TEMPLATE="$DOWNLOADED_TEMPLATE"

    info "Appli web ${n} : création du CT ${id} ($(webapp_hostname "$n"), ${ip}, ${WA_MEM[$n]} Mo, ${WA_CORES[$n]} cœur(s), ${WA_DISK[$n]})..."

    pct create "$id" "$TEMPLATE" \
        --hostname "$(webapp_hostname "$n")" \
        --description "Appli web ${n} : ${WA_DOMAINS[$n]} (créé par l'installateur homelab)" \
        --cores "${WA_CORES[$n]}" \
        --memory "${WA_MEM[$n]}" \
        --swap 512 \
        --rootfs "${GUEST_STORAGE}:${WA_DISK[$n]%G}" \
        --net0 "name=eth0,bridge=${PRIVATE_BRIDGE},firewall=1,gw=${PRIVATE_GW},ip=${ip}" \
        --unprivileged 1 \
        --features "nesting=1,keyctl=1" \
        --onboot 1 \
        ${ROOT_PASSWORD:+--password "$ROOT_PASSWORD"}

    pct start "$id"
    pct_wait_for_network "$id"

    local WORK pw
    WORK="$(mktemp -d)"
    pw="$(openssl rand -base64 30 | tr -dc 'A-Za-z0-9' | head -c 32)"
    [[ ${#pw} -ge 24 ]] || die "Génération du mot de passe MongoDB échouée."

    {
        printf 'MONGO_IMAGE=%s\n' "$MONGO_IMAGE"
        printf 'MONGO_ADMIN_USER=%s\n' "$MONGO_ADMIN_USER"
        printf 'MONGO_ADMIN_PASSWORD=%s\n' "$pw"
        printf 'MONGO_DB=%s\n' "${WA_DB[$n]}"
    } > "${WORK}/env"

    webapp_compose_text > "${WORK}/docker-compose.yml"
    webapp_sample_package > "${WORK}/package.json"
    webapp_sample_server > "${WORK}/server.js"

    cat > "${WORK}/install-webapp.sh" <<EOF_INSTALL
#!/usr/bin/env bash
set -Eeuo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl gnupg
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
cat > /etc/apt/sources.list.d/docker.sources <<'DOCKER_EOF'
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: trixie
Components: stable
Signed-By: /etc/apt/keyrings/docker.asc
DOCKER_EOF
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

cat > /etc/docker/daemon.json <<'DAEMON_EOF'
{ "log-driver": "json-file", "log-opts": { "max-size": "10m", "max-file": "3" } }
DAEMON_EOF
systemctl restart docker

mkdir -p ${WEBAPP_DIR}/app ${WEBAPP_DIR}/mongo-data
mv /root/webapp-env ${WEBAPP_DIR}/.env
mv /root/webapp-compose.yml ${WEBAPP_DIR}/docker-compose.yml
chmod 600 ${WEBAPP_DIR}/.env
[[ -f ${WEBAPP_DIR}/app/server.js ]]    || mv /root/webapp-server.js ${WEBAPP_DIR}/app/server.js
[[ -f ${WEBAPP_DIR}/app/package.json ]] || mv /root/webapp-package.json ${WEBAPP_DIR}/app/package.json
rm -f /root/webapp-server.js /root/webapp-package.json

cd ${WEBAPP_DIR}
docker compose pull
docker compose up -d
docker compose ps
EOF_INSTALL

    pct push "$id" "${WORK}/env"                /root/webapp-env --perms 0600
    pct push "$id" "${WORK}/docker-compose.yml" /root/webapp-compose.yml
    pct push "$id" "${WORK}/server.js"          /root/webapp-server.js
    pct push "$id" "${WORK}/package.json"       /root/webapp-package.json
    pct_push_script "$id" "${WORK}/install-webapp.sh" /root/install-webapp.sh
    rm -rf "$WORK"

    pct exec "$id" -- bash /root/install-webapp.sh || die "Appli web ${n} : installation de Docker/MongoDB échouée dans le CT ${id}."
    pct exec "$id" -- rm -f /root/install-webapp.sh || true

    info "Appli web ${n} : CT ${id} prêt (http://${ip%/*}:3000 ; identifiants MongoDB dans ${WEBAPP_DIR}/.env du CT)."
    webapp_wait_http "$n" /health || true
}

webapp_compose_text() {
    cat <<'COMPOSE_EOF'
services:
  mongo:
    image: ${MONGO_IMAGE}
    container_name: mongo
    restart: unless-stopped
    environment:
      - MONGO_INITDB_ROOT_USERNAME=${MONGO_ADMIN_USER}
      - MONGO_INITDB_ROOT_PASSWORD=${MONGO_ADMIN_PASSWORD}
      # MongoDB 8 et noyau Linux >= 6.19 (SERVER-121912) : voir ct/60-node.sh
      - GLIBC_TUNABLES=glibc.pthread.rseq=1
    volumes:
      - /opt/webapp/mongo-data:/data/db
    ports:
      - "127.0.0.1:27017:27017"
    healthcheck:
      test: ["CMD-SHELL", "mongosh --quiet --eval \"db.adminCommand('ping').ok\" || mongo --quiet --eval \"db.adminCommand('ping').ok\""]
      interval: 10s
      timeout: 10s
      retries: 12
      start_period: 20s

  node:
    image: node:lts-slim
    container_name: node
    restart: unless-stopped
    depends_on:
      mongo:
        condition: service_healthy
    working_dir: /app
    environment:
      - NODE_ENV=production
      - PORT=3000
      - MONGO_HOST=mongo
      - MONGO_USER=${MONGO_ADMIN_USER}
      - MONGO_PASSWORD=${MONGO_ADMIN_PASSWORD}
      - MONGO_DB=${MONGO_DB}
      - MONGO_URL=mongodb://${MONGO_ADMIN_USER}:${MONGO_ADMIN_PASSWORD}@mongo:27017/${MONGO_DB}?authSource=admin
    volumes:
      - /opt/webapp/app:/app
    ports:
      - "3000:3000"
    command: ["sh", "-c", "npm install --omit=dev --no-audit --no-fund && node server.js"]
COMPOSE_EOF
}

webapp_sample_package() {
    cat <<'PKG_EOF'
{
  "name": "homelab-webapp",
  "version": "1.0.0",
  "private": true,
  "main": "server.js",
  "dependencies": {
    "mongodb": "^6.0.0"
  }
}
PKG_EOF
}

webapp_sample_server() {
    cat <<'JS_EOF'
// Page d'attente : remplace-la par ton application (./install.sh --webapp-deploy <nom> <dossier>).
// Variables fournies : PORT, MONGO_URL (ou MONGO_HOST, MONGO_USER, MONGO_PASSWORD, MONGO_DB).
const http = require('http');
const { MongoClient } = require('mongodb');
const client = new MongoClient(process.env.MONGO_URL);

client.connect().then(() => {
  const db = client.db(process.env.MONGO_DB);
  http.createServer(async (req, res) => {
    try {
      await db.command({ ping: 1 });
      if (req.url === '/health') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        return res.end(JSON.stringify({ node: process.version, mongo: 'ok' }));
      }
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end('<!doctype html><meta charset="utf-8"><title>Bientôt en ligne</title><p>Site en préparation (Node + MongoDB : OK).</p>');
    } catch (e) {
      res.writeHead(500, { 'Content-Type': 'text/plain' });
      res.end('Erreur : ' + e.message + '\n');
    }
  }).listen(process.env.PORT || 3000);
}).catch((e) => { console.error(e); process.exit(1); });
JS_EOF
}

# Attend une réponse HTTP < 500 de l'appli (chemin $2, défaut /).
webapp_wait_http() {
    local n="$1" path="${2:-/}" i code
    for i in $(seq 1 18); do
        code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://${WA_IP[$n]%/*}:3000${path}" || true)"
        if [[ -n "$code" && "$code" != "000" && "$code" -lt 500 ]]; then
            info "Appli web ${n} : répond (HTTP ${code} sur ${path})."
            return 0
        fi
        sleep 10
    done
    warn "Appli web ${n} : pas de réponse sur ${path} (dernier code : ${code:-aucun}). Journaux :"
    pct exec "${WA_ID[$n]}" -- bash -c "cd ${WEBAPP_DIR} && docker compose ps && docker compose logs --tail 25 node" || true
    return 1
}

# ------------------------------------------------------------------ SWAG
# Conf nginx de SWAG d'une appli (sur stdout).
swag_webapp_conf() {
    local n="$1"
    cat <<CONF
# Appli web ${n} (CT ${WA_ID[$n]}) : générée par l'installateur homelab.
server {
    listen 443 ssl;
    listen [::]:443 ssl;

    server_name ${WA_DOMAINS[$n]};

    include /config/nginx/ssl.conf;

    client_max_body_size 100M;

    location / {
        include /config/nginx/proxy.conf;
        include /config/nginx/resolver.conf;
        proxy_pass http://${WA_IP[$n]%/*}:3000;
    }
}
CONF
}

# Texte shell (inséré dans les scripts de SWAG) qui écrit les confs de toutes les applis.
swag_webapps_conf_blocks() {
    local n out=""
    webapps_load
    for n in "${WEBAPP_LIST[@]}"; do
        out+="cat > /opt/swag/config/nginx/site-confs/webapp-${n}.conf <<'CONF_EOF'
$(swag_webapp_conf "$n")
CONF_EOF
"
    done
    printf '%s' "$out"
}

# Applique les noms à SWAG (certificat + confs + zone DNS + AdGuard) : repair_swag_subdomains.
webapps_swag_apply() {
    if [[ "${ENABLE_SWAG:-false}" != "true" ]] || ! pct status "$SWAG_ID" > /dev/null 2>&1; then
        warn "SWAG absent : l'appli n'est joignable que sur le réseau privé (http://IP:3000)."
        return 0
    fi
    repair_swag_subdomains
    info "Certificat : ./install.sh --run check_letsencrypt dans 2 minutes (doit lister tous les noms)."
}

# Après ajout/retrait : sauvegardes vzdump, dumps, surveillance, mises à jour Docker.
webapps_refresh_runtime() {
    if [[ "${ENABLE_BACKUP:-false}" == "true" ]] && command -v pvesh > /dev/null 2>&1; then
        configure_vzdump_job || warn "Tâche de sauvegarde non mise à jour (./install.sh --run configure_backups)."
    fi
    if [[ -f "${HOMELAB_RUNTIME_CONF:-/nonexistent}" ]]; then
        write_homelab_runtime_conf
        info "Configuration d'exécution mise à jour (dumps MongoDB, surveillance, mises à jour Docker)."
    fi
}

# ------------------------------------------------------------------ installation complète
create_webapps() {
    local n
    webapps_load
    (( ${#WEBAPP_LIST[@]} > 0 )) || return 0
    for n in "${WEBAPP_LIST[@]}"; do
        create_webapp_ct "$n"
    done
}

# ------------------------------------------------------------------ commandes
webapps_status() {

    local n st
    webapps_load
    if (( ${#WEBAPP_LIST[@]} == 0 )); then
        echo "Aucune appli web (ajout : ./install.sh --webapp-add <nom> <domaine[,domaine2]> [mémoire_Mo])."
        return 0
    fi
    echo "Applis web (${#WEBAPP_LIST[@]}) :"
    for n in "${WEBAPP_LIST[@]}"; do
        if webapp_ct_ok "$n" 2>/dev/null; then st="$(pct status "${WA_ID[$n]}" | awk '{print $2}')"
        elif pct status "${WA_ID[$n]}" > /dev/null 2>&1; then st="CONFLIT (CT ${WA_ID[$n]} = autre invité)"
        else st="à créer"; fi
        echo
        echo "  ${n}  [CT ${WA_ID[$n]} : ${st}]"
        echo "    noms     : ${WA_DOMAINS[$n]}"
        echo "    adresse  : ${WA_IP[$n]%/*}:3000   base : ${WA_DB[$n]}"
        echo "    ressources : ${WA_MEM[$n]} Mo, ${WA_CORES[$n]} cœur(s), ${WA_DISK[$n]}"
    done
    echo
    echo "SUBDOMAINS ajoutés : $(webapps_cert_hosts | paste -sd, -)"
    echo "EXTRA_DOMAINS      : $(webapps_extra_domains_csv)"
}

webapp_add() {

    local n="" doms="" mem="" force=false a d
    for a in "$@"; do
        case "$a" in
            --force) force=true ;;
            *) if [[ -z "$n" ]]; then n="${a,,}"
               elif [[ -z "$doms" ]]; then doms="${a,,}"
               elif [[ -z "$mem" ]]; then mem="$a"
               else die "Argument en trop : ${a}"; fi ;;
        esac
    done
    [[ -n "$n" && -n "$doms" ]] || die "Usage : ./install.sh --webapp-add <nom> <domaine[,domaine2...]> [mémoire_Mo] [--force]"
    [[ "$n" =~ $webapp_re_name ]] || die "Nom invalide : ${n} (lettres minuscules, chiffres, tirets)."
    [[ -z "$mem" || "$mem" =~ ^[0-9]+$ ]] || die "Mémoire invalide : ${mem} (en Mo, ex. 1536)."
    check_root

    webapps_load
    [[ -z "${WA_DOMAINS[$n]+x}" ]] || die "L'appli web ${n} existe déjà (./install.sh --webapps-status)."

    local -a dl=()
    IFS=', ' read -r -a dl <<< "$doms"
    for d in "${dl[@]}"; do [[ "$d" =~ $webapp_re_dom ]] || die "Nom de domaine invalide : ${d}"; done

    if [[ "${WEBAPP_DNS_CHECK:-true}" == "true" ]]; then
        webapp_dns_check "${dl[@]}" || {
            [[ "$force" == "true" ]] || die "Contrôle DNS échoué : rien n'a été modifié (--force pour passer outre, à tes risques)."
            warn "--force : on continue malgré le DNS."
        }
    fi

    local obj
    obj="$(printf '%s\n' "${dl[@]}" | jq -R . | jq -s --arg m "$mem" '{domaines: .} + (if $m != "" then {memoire: ($m | tonumber)} else {} end)')"
    webapp_json_set "$n" "$obj"
    if ! ( validate_webapps ); then        # sous-shell : on retire l'entrée invalide avant de s'arrêter
        webapp_json_set "$n" ""
        die "Appli web ${n} non ajoutée (voir l'erreur ci-dessus)."
    fi
    webapp_json_set "$n" "{\"id\": ${WA_ID[$n]}}"
    info "Appli web ${n} ajoutée à ${ANSWERS_FILE} (CT ${WA_ID[$n]}, ${WA_IP[$n]%/*}, noms : ${WA_DOMAINS[$n]})."

    create_webapp_ct "$n"
    webapps_swag_apply
    webapps_refresh_runtime

    info "Appli web ${n} : déploie ton site avec  ./install.sh --webapp-deploy ${n} <dossier>  (server.js + package.json + public/)."
}

# Copie un dossier de l'hôte dans le CT et remplace l'application (l'ancienne est archivée dans le CT).
webapp_deploy() {

    local n="${1:-}" src="${2:-}" id stamp
    webapp_require "$n"; n="${n,,}"
    [[ -n "$src" && -d "$src" ]] || die "Usage : ./install.sh --webapp-deploy ${n} <dossier>  (dossier introuvable : ${src:-?})"
    [[ -f "${src}/server.js" ]] || die "${src}/server.js absent : le conteneur lance « node server.js » (point d'entrée obligatoire)."
    [[ -f "${src}/package.json" ]] || warn "${src}/package.json absent : aucune dépendance ne sera installée."
    webapp_ct_ok "$n" || die "CT de l'appli ${n} absent (./install.sh --run create_webapp_ct ${n})."
    id="${WA_ID[$n]}"
    stamp="$(date +%Y%m%d-%H%M%S)"

    info "Appli web ${n} : archive de l'appli actuelle (${WEBAPP_DIR}/deploy-backups/app-${stamp}.tgz dans le CT, 5 conservées)..."
    pct exec "$id" -- bash -c "set -e; mkdir -p ${WEBAPP_DIR}/deploy-backups; chmod 700 ${WEBAPP_DIR}/deploy-backups
        tar -C ${WEBAPP_DIR} --exclude=app/node_modules -czf ${WEBAPP_DIR}/deploy-backups/app-${stamp}.tgz app
        ls -1t ${WEBAPP_DIR}/deploy-backups/app-*.tgz | tail -n +6 | xargs -r rm -f --
        rm -rf ${WEBAPP_DIR}/app.new && mkdir ${WEBAPP_DIR}/app.new"

    info "Appli web ${n} : copie de ${src} (sans node_modules ni .git)..."
    tar -C "$src" --exclude=./node_modules --exclude=./.git -cf - . \
        | pct exec "$id" -- tar -C "${WEBAPP_DIR}/app.new" --no-same-owner -xf - \
        || die "Copie échouée (l'appli en place n'a pas été touchée)."

    pct exec "$id" -- bash -c "set -e; cd ${WEBAPP_DIR}; rm -rf app.old; mv app app.old; mv app.new app; rm -rf app.old
        docker compose restart node" || die "Remplacement échoué : voir ${WEBAPP_DIR} dans le CT ${id} (archive : deploy-backups/app-${stamp}.tgz)."

    info "Appli web ${n} : déployée, conteneur node redémarré (npm install en cours, ~1 min)."
    webapp_wait_http "$n" / || warn "Retour arrière : pct exec ${id} -- tar -C ${WEBAPP_DIR} -xzf ${WEBAPP_DIR}/deploy-backups/app-${stamp}.tgz (après rm -rf ${WEBAPP_DIR}/app), puis webapp_restart ${n}."
}

webapp_restart() {
    webapp_require "${1:-}"
    pct exec "${WA_ID[${1,,}]}" -- bash -c "cd ${WEBAPP_DIR} && docker compose restart node"
    webapp_wait_http "${1,,}" / || true
}

webapp_logs() {
    webapp_require "${1:-}"
    pct exec "${WA_ID[${1,,}]}" -- bash -c "cd ${WEBAPP_DIR} && docker compose ps && docker compose logs --tail ${2:-50} node mongo"
}

# Dump immédiat de la base d'une appli vers ${APPS_DIR}/backups/db/webapp-<nom>/.
webapp_mongo_backup() {
    webapp_require "${1:-}"
    [[ -x /usr/local/sbin/homelab-db-dump ]] || die "Dump non installé (./install.sh --run configure_db_dump)."
    webapps_refresh_runtime
    /usr/local/sbin/homelab-db-dump "webapp-${1,,}"
}

# Restaure une archive mongodump (--archive --gzip) dans la base de l'appli. Les collections présentes dans
# l'archive REMPLACENT les existantes (--drop). ancienne_base : nom de la base dans l'archive, si différent.
webapp_mongo_restore() {

    local n="${1:-}" f="${2:-}" from="${3:-}" id ns=""
    webapp_require "$n"; n="${n,,}"
    [[ -f "$f" ]] || die "Usage : ./install.sh --run webapp_mongo_restore ${n} <archive.gz> [ancienne_base]  (fichier introuvable : ${f:-?})"
    [[ -z "$from" || "$from" =~ ^[A-Za-z0-9_-]+$ ]] || die "Nom de base invalide : ${from}"
    gzip -t "$f" 2>/dev/null || die "${f} n'est pas une archive gzip (mongodump --archive=... --gzip)."
    webapp_ct_ok "$n" || die "CT de l'appli ${n} absent."
    id="${WA_ID[$n]}"

    if [[ -x /usr/local/sbin/homelab-db-dump ]]; then
        info "Appli web ${n} : dump de sécurité de la base actuelle avant restauration..."
        webapps_refresh_runtime
        /usr/local/sbin/homelab-db-dump "webapp-${n}" || die "Dump de sécurité échoué : restauration annulée."
    else
        warn "Pas de dump de sécurité (dump des bases non installé)."
    fi

    [[ -n "$from" && "$from" != "${WA_DB[$n]}" ]] && ns="--nsFrom '${from}.*' --nsTo '${WA_DB[$n]}.*'"

    pct push "$id" "$f" /root/webapp-restore.archive.gz --perms 0600
    pct exec "$id" -- bash -c "set -e; cd ${WEBAPP_DIR}; set -a; . ./.env; set +a
        docker cp /root/webapp-restore.archive.gz mongo:/tmp/restore.archive.gz
        trap 'docker exec mongo rm -f /tmp/restore.archive.gz; rm -f /root/webapp-restore.archive.gz' EXIT
        docker exec mongo mongorestore --username \"\$MONGO_ADMIN_USER\" --password \"\$MONGO_ADMIN_PASSWORD\" \
            --authenticationDatabase admin --archive=/tmp/restore.archive.gz --gzip --drop ${ns}" \
        || die "Restauration échouée (voir le message de mongorestore ci-dessus)."
    info "Appli web ${n} : base ${WA_DB[$n]} restaurée depuis ${f}."
    webapp_restart "$n"
}

webapp_remove() {

    local n="${1:-}" purge="${2:-}" id
    webapp_require "$n"; n="${n,,}"
    [[ -z "$purge" || "$purge" == "purge" ]] || die "Usage : ./install.sh --webapp-remove ${n} [purge]"
    check_root
    id="${WA_ID[$n]}"

    if webapp_ct_ok "$n"; then
        if [[ -x /usr/local/sbin/homelab-db-dump ]] && pct status "$id" | grep -q running; then
            info "Appli web ${n} : dernier dump de la base..."
            /usr/local/sbin/homelab-db-dump "webapp-${n}" || warn "Dernier dump échoué."
        fi
        if [[ "$purge" == "purge" ]]; then
            pct stop "$id" > /dev/null 2>&1 || true
            pct destroy "$id" --purge || die "Destruction du CT ${id} échouée."
            info "Appli web ${n} : CT ${id} détruit."
        else
            pct stop "$id" > /dev/null 2>&1 || true
            pct set "$id" --onboot 0
            info "Appli web ${n} : CT ${id} arrêté et conservé (destruction : pct destroy ${id} --purge)."
        fi
    fi

    if [[ "${ENABLE_SWAG:-false}" == "true" ]] && pct status "$SWAG_ID" > /dev/null 2>&1; then
        pct exec "$SWAG_ID" -- rm -f "/opt/swag/config/nginx/site-confs/webapp-${n}.conf" || true
    fi
    webapp_json_set "$n" ""
    info "Appli web ${n} retirée de ${ANSWERS_FILE} (les dumps restent dans ${APPS_DIR}/backups/db/webapp-${n})."
    webapps_swag_apply
    webapps_refresh_runtime
    warn "Pense à supprimer chez ton registraire les enregistrements DNS devenus inutiles."
}
