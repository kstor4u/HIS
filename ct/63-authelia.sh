###############################################################################
#             AUTHELIA : AUTHENTIFICATION UNIQUE (SSO) DEVANT SWAG             #
###############################################################################

# Architecture (2.64.0, phase 1)
# ------------------------------
#  - Un CT LXC (AUTH_ID, défaut 112) fait tourner Authelia dans Docker (port 9091), servi par SWAG sur
#    https://<AUTH_SUBDOMAIN>.<DOMAIN> (portail de connexion).
#  - SWAG protège un site en lui ajoutant deux fichiers d'inclusion écrits par le script :
#      /config/nginx/homelab-authelia-server.conf    (dans le bloc server : point d'accès interne vers Authelia)
#      /config/nginx/homelab-authelia-location.conf  (dans la location : auth_request + redirection vers le portail)
#    Méthode officielle Authelia ≥ 4.38 (point d'accès /api/authz/auth-request).
#  - Sites protégés en 2.64.0 : les cartes (MAPS_AUTH=authelia, ou auto avec ENABLE_AUTH). Une seule connexion
#    vaut pour tous les sites protégés du domaine (cookie de session sur DOMAIN).
#  - Comptes : fichier /opt/authelia/config/users_database.yml (créé une seule fois ; jamais écrasé ensuite).
#    Premier compte : AUTH_USER (défaut ADMIN_USER), mot de passe AUTH_PASSWORD (généré, gardé dans
#    proxmox-homelab-secrets.json). Réinitialiser : ./install.sh --run auth_user_reset
#  - Politique : AUTH_POLICY=one_factor (mot de passe) ou two_factor (mot de passe + code TOTP). Les codes
#    de vérification (inscription TOTP, mot de passe oublié) sont écrits dans /opt/authelia/config/notification.txt
#    (pas de mail en phase 1) : ./install.sh --run auth_notifications
#  - Phase 2 (à venir) : Authelia fournisseur OpenID Connect pour Immich, Sync-in 2, Nextcloud.

generate_auth_secrets() {

    local v
    for v in AUTH_PASSWORD AUTH_JWT_SECRET AUTH_SESSION_SECRET AUTH_STORAGE_KEY; do
        if [[ -z "${!v-}" ]]; then
            printf -v "$v" '%s' "$(openssl rand -base64 64 | tr -dc 'A-Za-z0-9' | head -c 48)"
        fi
        [[ -n "${!v}" ]] || die "Échec de génération de ${v}."
    done
    return 0
}

auth_user_name() { printf '%s' "${AUTH_USER:-${ADMIN_USER:-admin}}"; }
auth_user_email() { printf '%s' "${AUTH_EMAIL:-${LE_EMAIL:-admin@${DOMAIN}}}"; }

# Noms complets protégés par Authelia (un par ligne).
auth_protected_fqdns() {
    if declare -F maps_auth_mode > /dev/null && [[ "${ENABLE_MAPS:-false}" == "true" && "$(maps_auth_mode)" == "authelia" ]]; then
        sd_fqdns MAPS_SUBDOMAIN | tr ' ' '\n'
    fi
    return 0
}

auth_portal_url() { printf 'https://%s' "$(sd_fqdns AUTH_SUBDOMAIN | awk '{print $1}')"; }

# configuration.yml d'Authelia (sur stdout). Secrets en clair : fichier poussé en 0600 dans le CT.
auth_config_yaml() {

    local f rules="" policy="${AUTH_POLICY:-one_factor}"

    for f in $(auth_protected_fqdns); do
        rules+="    - domain: '${f}'
      policy: '${policy}'
"
    done

    # Sans site protégé, une règle neutre garde un fichier valide (la politique par défaut refuse tout).
    [[ -n "$rules" ]] || rules="    - domain: '$(sd_fqdns AUTH_SUBDOMAIN | awk '{print $1}')'
      policy: 'bypass'
"

    cat <<YAML
# Généré par proxmox-homelab-install ${SCRIPT_VERSION} : réécrit à chaque lancement (modifier le fichier de réponses).
server:
  address: 'tcp://:9091/'

log:
  level: 'info'

theme: 'auto'

totp:
  issuer: '${DOMAIN}'

identity_validation:
  reset_password:
    jwt_secret: '${AUTH_JWT_SECRET}'

authentication_backend:
  file:
    path: '/config/users_database.yml'
    password:
      algorithm: 'argon2'

access_control:
  default_policy: 'deny'
  rules:
${rules}
session:
  secret: '${AUTH_SESSION_SECRET}'
  inactivity: '${AUTH_SESSION_INACTIVITY:-1d}'
  expiration: '${AUTH_SESSION_EXPIRATION:-7d}'
  remember_me: '1M'
  cookies:
    - domain: '${DOMAIN}'
      authelia_url: '$(auth_portal_url)'

regulation:
  max_retries: 5
  find_time: '10m'
  ban_time: '30m'

storage:
  encryption_key: '${AUTH_STORAGE_KEY}'
  local:
    path: '/config/db.sqlite3'

notifier:
  filesystem:
    filename: '/config/notification.txt'
YAML
}

auth_compose_text() {
    cat <<COMPOSE
services:
  authelia:
    image: ${AUTH_IMAGE}
    container_name: authelia
    restart: unless-stopped
    environment:
      - TZ=${TIMEZONE:-Europe/Paris}
    volumes:
      - /opt/authelia/config:/config
    ports:
      - "9091:9091"
COMPOSE
}

auth_ct_ok() { pct status "$AUTH_ID" > /dev/null 2>&1 && [[ "$(pct config "$AUTH_ID" 2> /dev/null | awk '/^hostname:/ {print $2}')" == "$AUTH_HOSTNAME" ]]; }

# Pousse configuration.yml + compose dans le CT et (re)démarre Authelia ; crée le compte s'il n'y a pas de fichier d'utilisateurs.
auth_apply() {

    auth_ct_ok || die "AUTH : le CT ${AUTH_ID} (${AUTH_HOSTNAME}) n'existe pas (ENABLE_AUTH=keep puis ./install.sh)."
    generate_auth_secrets
    pct status "$AUTH_ID" 2> /dev/null | grep -q running || pct start "$AUTH_ID"

    local WORK user email
    WORK="$(mktemp -d)"
    user="$(auth_user_name)"
    email="$(auth_user_email)"
    [[ "$user" =~ ^[a-z_][a-z0-9_.-]{0,31}$ ]] || die "AUTH_USER « ${user} » invalide (minuscules, chiffres, . _ -)."

    auth_config_yaml > "${WORK}/configuration.yml"
    auth_compose_text > "${WORK}/docker-compose.yml"
    printf 'AUTH_USER=%q\nAUTH_EMAIL=%q\nAUTH_PASSWORD=%q\nAUTH_IMAGE=%q\n' "$user" "$email" "$AUTH_PASSWORD" "$AUTH_IMAGE" > "${WORK}/user.env"

    pct exec "$AUTH_ID" -- mkdir -p /opt/authelia/config
    pct push "$AUTH_ID" "${WORK}/configuration.yml" /opt/authelia/config/configuration.yml --perms 0600
    pct push "$AUTH_ID" "${WORK}/docker-compose.yml" /opt/authelia/docker-compose.yml
    pct push "$AUTH_ID" "${WORK}/user.env" /root/auth-user.env --perms 0600
    rm -rf "$WORK"

    pct exec "$AUTH_ID" -- bash -c '
        set -euo pipefail
        . /root/auth-user.env
        cd /opt/authelia
        docker compose pull -q
        if [[ ! -s config/users_database.yml ]]; then
            hash="$(docker run --rm "$AUTH_IMAGE" authelia crypto hash generate argon2 --password "$AUTH_PASSWORD" | sed -n "s/^Digest: //p")"
            [[ "$hash" == \$argon2* ]] || { echo "Hachage du mot de passe impossible" >&2; exit 1; }
            umask 077
            cat > config/users_database.yml <<USERS
users:
  ${AUTH_USER}:
    disabled: false
    displayname: "${AUTH_USER}"
    password: "${hash}"
    email: "${AUTH_EMAIL}"
    groups:
      - admins
USERS
            echo "Compte Authelia créé : ${AUTH_USER}"
        fi
        rm -f /root/auth-user.env
        docker compose up -d --force-recreate
    ' || die "AUTH : démarrage d'Authelia impossible (./install.sh --run auth_logs)."

    verify_auth || true
}

create_auth_ct() {

    if pct status "$AUTH_ID" > /dev/null 2>&1; then
        if auth_ct_ok; then
            info "AUTH : le CT ${AUTH_ID} existe déjà, mise à jour de la configuration."
            auth_apply
        else
            warn "CT ${AUTH_ID} existe déjà mais ne s'appelle pas ${AUTH_HOSTNAME} : création AUTH ignorée (AUTH_ID ?)."
        fi
        return 0
    fi

    generate_auth_secrets
    download_debian_lxc_template

    info "Création du CT AUTH ${AUTH_ID} (Authelia)..."

    pct create "$AUTH_ID" \
        "$DOWNLOADED_TEMPLATE" \
        --hostname "$AUTH_HOSTNAME" \
        --cores "$AUTH_CORES" \
        --memory "$AUTH_MEMORY" \
        --swap 256 \
        --rootfs "${GUEST_STORAGE}:${AUTH_DISK%G}" \
        --net0 "name=eth0,bridge=${PRIVATE_BRIDGE},firewall=1,gw=${AUTH_GATEWAY},ip=${AUTH_IP}" \
        --unprivileged 1 \
        --features "nesting=1,keyctl=1" \
        --onboot 1 \
        --password "$ROOT_PASSWORD"

    pct start "$AUTH_ID"
    pct_wait_for_network "$AUTH_ID"

    local WORK
    WORK="$(mktemp -d)"
    cat > "${WORK}/install-auth.sh" <<'EOF_INSTALL'
#!/usr/bin/env bash
set -Eeuo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl gnupg
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
cat > /etc/apt/sources.list.d/docker.sources <<DOCKER_EOF
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: ${VERSION_CODENAME}
Components: stable
Signed-By: /etc/apt/keyrings/docker.asc
DOCKER_EOF
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
mkdir -p /opt/authelia/config
chmod 700 /opt/authelia/config
EOF_INSTALL
    pct_push_script "$AUTH_ID" "${WORK}/install-auth.sh" /root/install-auth.sh
    rm -rf "$WORK"
    pct exec "$AUTH_ID" -- bash /root/install-auth.sh || die "AUTH : installation de Docker dans le CT ${AUTH_ID} échouée."

    auth_apply
    info "AUTH : portail $(auth_portal_url) (compte $(auth_user_name), mot de passe dans le résumé et dans ${SECRETS_FILE})."
}

reconfigure_auth() {
    info "AUTH : mode run, réécriture de la configuration d'Authelia (sites protégés, politique)..."
    auth_apply
}

verify_auth() {
    local i
    for i in {1..20}; do
        if pct exec "$AUTH_ID" -- curl -fsS -o /dev/null http://127.0.0.1:9091/api/health 2> /dev/null; then
            info "AUTH : Authelia répond (http://${AUTH_IP%%/*}:9091/api/health)."
            return 0
        fi
        sleep 3
    done
    warn "AUTH : Authelia ne répond pas. Journaux : ./install.sh --run auth_logs"
    return 1
}

# Nouveau mot de passe pour le premier compte : $1 = mot de passe (vide = généré). Usage : ./install.sh --run auth_user_reset
auth_user_reset() {
    auth_ct_ok || die "AUTH : CT ${AUTH_ID} absent."
    AUTH_PASSWORD="${1:-$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 24)}"
    [[ "$AUTH_PASSWORD" =~ ^[A-Za-z0-9]{8,}$ ]] || die "Mot de passe : 8 caractères alphanumériques minimum."
    pct exec "$AUTH_ID" -- mv -f /opt/authelia/config/users_database.yml "/opt/authelia/config/users_database.yml.$(date +%Y%m%d-%H%M%S)" 2> /dev/null || true
    auth_apply
    secrets_persist
    info "AUTH : compte $(auth_user_name), nouveau mot de passe : ${AUTH_PASSWORD} (aussi dans ${SECRETS_FILE}). Les autres comptes de l'ancien fichier sont dans users_database.yml.<date>."
}

auth_notifications() { pct exec "$AUTH_ID" -- tail -n 30 /opt/authelia/config/notification.txt 2> /dev/null || info "AUTH : aucune notification pour l'instant."; }
auth_logs() { pct exec "$AUTH_ID" -- docker logs --tail 100 authelia; }
auth_restart() { pct exec "$AUTH_ID" -- docker restart authelia > /dev/null && verify_auth; }

# --- SWAG : portail + fichiers d'inclusion ---

swag_auth_conf() {
    cat <<CONF
server {
    listen 443 ssl;
    listen [::]:443 ssl;

    server_name $(sd_fqdns AUTH_SUBDOMAIN);

    include /config/nginx/ssl.conf;

    location / {
        include /config/nginx/proxy.conf;
        include /config/nginx/resolver.conf;
        proxy_pass http://${AUTH_IP%%/*}:9091;
    }
}
CONF
}

swag_authelia_server_snippet() {
    cat <<CONF
# Généré par proxmox-homelab-install : point d'accès interne vers Authelia (à inclure dans un bloc server).
location /internal/authelia/authz {
    internal;
    proxy_pass http://${AUTH_IP%%/*}:9091/api/authz/auth-request;
    proxy_set_header X-Original-Method \$request_method;
    proxy_set_header X-Original-URL \$scheme://\$http_host\$request_uri;
    proxy_set_header X-Forwarded-For \$remote_addr;
    proxy_set_header Content-Length "";
    proxy_set_header Connection "";
    proxy_pass_request_body off;
    proxy_http_version 1.1;
    proxy_cache_bypass \$cookie_session;
    proxy_no_cache \$cookie_session;
    proxy_buffers 4 32k;
    client_body_buffer_size 128k;
}
CONF
}

swag_authelia_location_snippet() {
    cat <<'CONF'
# Généré par proxmox-homelab-install : contrôle Authelia (à inclure dans une location).
auth_request /internal/authelia/authz;
auth_request_set $user $upstream_http_remote_user;
auth_request_set $groups $upstream_http_remote_groups;
auth_request_set $name $upstream_http_remote_name;
auth_request_set $email $upstream_http_remote_email;
proxy_set_header Remote-User $user;
proxy_set_header Remote-Groups $groups;
proxy_set_header Remote-Name $name;
proxy_set_header Remote-Email $email;
auth_request_set $redirection_url $upstream_http_location;
error_page 401 =302 $redirection_url;
CONF
}

# Texte shell (exécuté dans le CT SWAG) : portail + inclusions. Vide si ENABLE_AUTH n'est pas actif.
swag_auth_conf_blocks() {
    [[ "${ENABLE_AUTH:-false}" == "true" && -n "${AUTH_SUBDOMAIN:-}" ]] || return 0
    printf '%s' "cat > /opt/swag/config/nginx/site-confs/${AUTH_SUBDOMAIN}.conf <<'CONF_EOF'
$(swag_auth_conf)
CONF_EOF

cat > /opt/swag/config/nginx/homelab-authelia-server.conf <<'CONF_EOF'
$(swag_authelia_server_snippet)
CONF_EOF

cat > /opt/swag/config/nginx/homelab-authelia-location.conf <<'CONF_EOF'
$(swag_authelia_location_snippet)
CONF_EOF

"
}
