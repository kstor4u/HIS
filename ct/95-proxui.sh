###############################################################################
#                         PROXUI (CT LXC dédié)                              #
###############################################################################

# ProxUI tourne dans un CT non privilégié avec Docker imbriqué. Il communique
# avec Proxmox par l'API HTTPS ; aucun socket Docker ni accès root hôte n'est monté.
# L'interface est publiée uniquement derrière SWAG (HTTPS).

create_proxui_ct() {
    if pct status "$PROXUI_ID" >/dev/null 2>&1; then
        warn "CT ProxUI ${PROXUI_ID} existe déjà. Création ignorée ; utilise ./install.sh --run proxui_update."
        return 0
    fi

    [[ -n "$PROXUI_SUBDOMAIN" ]] || die "PROXUI_SUBDOMAIN doit être défini pour fournir HTTPS via SWAG."
    [[ "$ENABLE_SWAG" == "true" ]] || die "ProxUI nécessite SWAG actif pour terminer TLS. Active ENABLE_SWAG."
    [[ -n "$DOMAIN" ]] || die "DOMAIN doit être défini pour ProxUI."

    download_debian_lxc_template
    info "Création du CT ProxUI ${PROXUI_ID} (non privilégié)..."
    pct create "$PROXUI_ID" "$DOWNLOADED_TEMPLATE" \
        --hostname "$PROXUI_HOSTNAME" --cores "$PROXUI_CORES" \
        --memory "$PROXUI_MEMORY" --swap 1024 \
        --rootfs "${GUEST_STORAGE}:${PROXUI_DISK%G}" \
        --net0 "name=eth0,bridge=${PRIVATE_BRIDGE},firewall=1,gw=${PROXUI_GATEWAY},ip=${PROXUI_IP}" \
        --unprivileged 1 --features "nesting=1" --onboot 1 --password "$ROOT_PASSWORD"
    pct start "$PROXUI_ID"
    pct_wait_for_network "$PROXUI_ID"

    local work env_file session_secret encryption_key origin
    work="$(mktemp -d)"
    env_file="${work}/proxui.env"
    session_secret="$(openssl rand -base64 48)"
    encryption_key="$(openssl rand -base64 32)"
    origin="https://${PROXUI_SUBDOMAIN}.${DOMAIN}"
    cat > "$env_file" <<EOF_ENV
NODE_ENV=production
PORT=3000
MONGODB_URI=mongodb://mongodb:27017/proxos
FRONTEND_ORIGIN=${origin}
SESSION_SECRET=${session_secret}
SESSION_MAX_AGE_MS=86400000
BOOTSTRAP_ADMIN_ENABLED=true
PROXMOX_TEST_ENDPOINT_ENABLED=false
PROXMOX_ALLOWED_CIDRS=${PRIVATE_GW}/32
PROXOS_ENCRYPTION_KEY=${encryption_key}
TELEGRAM_BOT_TOKEN=
TELEGRAM_USER_MAP={}
EOF_ENV
    chmod 600 "$env_file"

    cat > "${work}/install-proxui.sh" <<'EOF_INSTALL'
#!/usr/bin/env bash
set -Eeuo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl git gnupg
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${VERSION_CODENAME} stable" > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
mkdir -p /opt/proxui/backend
git clone --depth 1 https://github.com/kstor4u/ProxOS.git /opt/proxui/source
cp /root/proxui.env /opt/proxui/source/backend/.env
chmod 600 /opt/proxui/source/backend/.env
# SWAG atteint l'interface via le réseau privé du CT ; aucun port n'est publié sur Internet directement.
printf 'PROXUI_BIND_ADDRESS=0.0.0.0\\n' > /opt/proxui/source/deployment/.env
chmod 600 /opt/proxui/source/deployment/.env
cd /opt/proxui/source/deployment
docker compose up -d --build
docker compose ps
EOF_INSTALL
    pct push "$PROXUI_ID" "$env_file" /root/proxui.env --perms 0600
    pct push "$PROXUI_ID" "${work}/install-proxui.sh" /root/install-proxui.sh
    pct exec "$PROXUI_ID" -- chmod 700 /root/install-proxui.sh
    rm -rf "$work"
    pct exec "$PROXUI_ID" -- bash /root/install-proxui.sh \
        || die "Installation ProxUI échouée. Diagnostic : pct exec ${PROXUI_ID} -- bash -lc 'cd /opt/proxui/source/deployment && docker compose logs --tail=100'."

    info "ProxUI installé dans le CT ${PROXUI_ID}. URL HTTPS prévue : ${origin}"
    info "Le premier compte administrateur doit être créé pendant que BOOTSTRAP_ADMIN_ENABLED=true."
    info "Après création, désactive le bootstrap : ./install.sh --run proxui_bootstrap_disable"
    if [[ "$ENABLE_SWAG" == "true" ]]; then
        repair_swag_subdomains || warn "ProxUI installé, mais la configuration HTTPS SWAG reste à vérifier."
    fi
    verify_proxui
}

reconfigure_proxui() {
    pct status "$PROXUI_ID" >/dev/null 2>&1 || die "CT ProxUI ${PROXUI_ID} absent."
    pct status "$PROXUI_ID" | grep -q running || pct start "$PROXUI_ID"
    info "ProxUI : mise à jour des fichiers de proxy SWAG et contrôle de la stack."
    repair_swag_subdomains || true
    verify_proxui
}

proxui_update() {
    pct status "$PROXUI_ID" >/dev/null 2>&1 || die "CT ProxUI ${PROXUI_ID} absent."
    pct exec "$PROXUI_ID" -- bash -lc 'cd /opt/proxui/source && git pull --ff-only && cd deployment && docker compose up -d --build'
    verify_proxui
}

proxui_bootstrap_disable() {
    pct status "$PROXUI_ID" >/dev/null 2>&1 || die "CT ProxUI ${PROXUI_ID} absent."
    pct exec "$PROXUI_ID" -- bash -lc '
        set -e
        f=/opt/proxui/source/backend/.env
        sed -i "s/^BOOTSTRAP_ADMIN_ENABLED=.*/BOOTSTRAP_ADMIN_ENABLED=false/" "$f"
        cd /opt/proxui/source/deployment
        docker compose up -d --force-recreate backend
    '
    info "ProxUI : création du premier administrateur désactivée."
}

proxui_status() {
    pct status "$PROXUI_ID" || return 1
    pct exec "$PROXUI_ID" -- bash -lc 'cd /opt/proxui/source/deployment && docker compose ps'
}

verify_proxui() {
    local code=""
    for _ in {1..18}; do
        code="$(curl -ksS -o /dev/null -w '%{http_code}' --max-time 5 "https://${PROXUI_SUBDOMAIN}.${DOMAIN}/" 2>/dev/null || true)"
        [[ "$code" =~ ^(200|301|302|307)$ ]] && break
        sleep 5
    done
    if [[ "$code" =~ ^(200|301|302|307)$ ]]; then
        info "ProxUI : interface HTTPS joignable (HTTP ${code})."
    else
        warn "ProxUI : interface HTTPS non vérifiée (dernier code : ${code:-aucun}). Vérifie DNS, certificat SWAG et ./install.sh --run proxui_status."
    fi
    return 0
}
