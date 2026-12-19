###############################################################################
#                              HUGE PAGES                                     #
###############################################################################

configure_hugepages() {

    info "Configuration HugePages hôte..."

    cat > /etc/sysctl.d/99-xmrig-hugepages.conf <<EOF
vm.nr_hugepages=${HUGEPAGES_COUNT}
EOF

    sysctl --system

    mkdir -p "$HUGEPAGES_MOUNT"

    if ! mountpoint -q "$HUGEPAGES_MOUNT"; then

        mount -t hugetlbfs \
            -o pagesize=2M,mode=1777 \
            none \
            "$HUGEPAGES_MOUNT"
    fi

    if ! grep -q "$HUGEPAGES_MOUNT" /etc/fstab; then

        printf \
            'none %s hugetlbfs pagesize=2M,mode=1777 0 0\n' \
            "$HUGEPAGES_MOUNT" >> /etc/fstab
    fi

    mountpoint -q "$HUGEPAGES_MOUNT" \
        || die "HugePages non montées."

    local CURRENT_HUGEPAGES

    CURRENT_HUGEPAGES="$(sysctl -n vm.nr_hugepages)"

    # Le noyau ne réserve que ce qu'il trouve en mémoire LIBRE ET CONTIGUË
    # (2 Mo par page) : sur un hôte déjà en service, la mémoire est souvent
    # fragmentée. On libère le cache, on compacte la mémoire, puis on
    # redemande, quelques fois, avant d'abandonner.
    if [[ "$CURRENT_HUGEPAGES" -lt "$HUGEPAGES_COUNT" ]]; then

        warn "HugePages : ${CURRENT_HUGEPAGES}/${HUGEPAGES_COUNT} obtenues (mémoire fragmentée ou insuffisante) : compactage de la mémoire puis nouvel essai..."

        local TRY

        for TRY in 1 2 3 4 5; do

            sync
            echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true
            echo 1 > /proc/sys/vm/compact_memory 2>/dev/null || true
            sysctl -q -w "vm.nr_hugepages=${HUGEPAGES_COUNT}" >/dev/null 2>&1 || true

            CURRENT_HUGEPAGES="$(sysctl -n vm.nr_hugepages)"

            info "HugePages : essai ${TRY}/5 : ${CURRENT_HUGEPAGES}/${HUGEPAGES_COUNT}."

            [[ "$CURRENT_HUGEPAGES" -ge "$HUGEPAGES_COUNT" ]] && break

            sleep 3
        done
    fi

    [[ "$CURRENT_HUGEPAGES" -ge "$HUGEPAGES_COUNT" ]] \
        || die "Nombre de HugePages insuffisant : ${CURRENT_HUGEPAGES} obtenues sur ${HUGEPAGES_COUNT} demandées, même après compactage de la mémoire (voir « grep -i huge /proc/meminfo » et « free -m »). Baisse HUGEPAGES_COUNT (au plus ${CURRENT_HUGEPAGES}), libère de la mémoire (VM/CT arrêtés), ou réserve les pages au démarrage de l'hôte (hugepages=${HUGEPAGES_COUNT} dans GRUB_CMDLINE_LINUX_DEFAULT puis update-grub et redémarrage)."
}

###############################################################################
#                              MSR (RandomX)                                  #
###############################################################################

# Applique le réglage MSR recommandé par XMRig pour RandomX : Intel
# (préfetchers désactivés via 0x1a4) ou AMD Zen1 à Zen5 (registres
# 0xc0011020-2b), détection automatique ; gain typique 5-15% de hashrate. Fait sur l'HÔTE, pas dans le CT XMRig : les MSR
# sont un état du CPU physique partagé par tout l'hôte, pas quelque
# chose qu'un conteneur (même privilégié) peut régler pour lui-même -
# XMRig continuera d'afficher un avertissement MSR dans le CT, ignorable
# une fois que ce service a tourné sur l'hôte.
#
# Le module "msr" est déchargé juste après l'écriture (sauf s'il était
# déjà chargé par autre chose) : le réglage reste actif dans le CPU,
# mais /dev/cpu/*/msr, qui permet d'écrire n'importe quel registre du
# processeur, ne reste pas exposé en permanence.
configure_msr_optimization() {

    info "Configuration de l'optimisation MSR (RandomX) sur l'hôte..."

    if ! dpkg -s msr-tools >/dev/null 2>&1; then

        apt-get install -y --no-remove msr-tools || {
            warn "Échec de l'installation de msr-tools : optimisation MSR ignorée (XMRig fonctionnera quand même, juste avec un hashrate un peu plus faible)."
            return 0
        }
    fi

    cat > /usr/local/sbin/xmrig-msr-tune.sh <<'EOF'
#!/usr/bin/env bash

set -Eeuo pipefail

# Réglages MSR RandomX recommandés par XMRig (scripts/randomx_boost.sh),
# choisis selon le fabricant et la génération du CPU.

VENDOR="$(awk -F': *' '/^vendor_id/{print $2; exit}' /proc/cpuinfo)"
FAMILY="$(awk -F': *' '/^cpu family/{print $2; exit}' /proc/cpuinfo)"
MODEL="$(awk -F': *' '/^model[ \t]*:/{print $2; exit}' /proc/cpuinfo)"
NAME="$(awk -F': *' '/^model name/{print $2; exit}' /proc/cpuinfo)"

# Chaque entrée : "registre valeur"
WRITES=()
LABEL=""

case "$VENDOR" in
    GenuineIntel)
        LABEL="Intel"
        # Désactive les 4 préfetchers matériels.
        WRITES=("0x1a4 0xf")
        ;;
    AuthenticAMD)
        case "$FAMILY" in
            23)
                LABEL="AMD Zen1/Zen+/Zen2"
                WRITES=("0xc0011020 0x0" "0xc0011021 0x40" "0xc0011022 0x1510000" "0xc001102b 0x2000cc16")
                ;;
            25)
                if [[ "$MODEL" == "97" ]]; then
                    LABEL="AMD Zen4"
                    WRITES=("0xc0011020 0x4400000000000" "0xc0011021 0x4000000000040" "0xc0011022 0x8680000401570000" "0xc001102b 0x2040cc10")
                else
                    LABEL="AMD Zen3"
                    WRITES=("0xc0011020 0x4480000000000" "0xc0011021 0x1c000200000040" "0xc0011022 0xc000000401500000" "0xc001102b 0x2000cc14")
                fi
                ;;
            26)
                LABEL="AMD Zen5"
                WRITES=("0xc0011020 0x4400000000000" "0xc0011021 0x4000000000040" "0xc0011022 0x8680000401570000" "0xc001102b 0x2040cc10")
                ;;
            *)
                echo "CPU AMD famille ${FAMILY} non gérée (${NAME:-inconnu}) : réglage MSR ignoré." >&2
                exit 0
                ;;
        esac
        ;;
    *)
        echo "CPU ${VENDOR:-inconnu} non géré : réglage MSR ignoré." >&2
        exit 0
        ;;
esac

MODULE_WAS_LOADED=false

if lsmod | grep -q '^msr '; then
    MODULE_WAS_LOADED=true
fi

modprobe msr

for entry in "${WRITES[@]}"; do
    # shellcheck disable=SC2086
    wrmsr -a ${entry}
done

# Relecture sur le cœur 0, pour le journal (journalctl -u xmrig-msr-tune).
echo "MSR appliqués : ${LABEL} (${NAME:-?}, famille ${FAMILY}, modèle ${MODEL})"
for entry in "${WRITES[@]}"; do
    reg="${entry%% *}"
    echo "  ${reg} = 0x$(rdmsr -p 0 "$reg") (attendu ${entry#* })"
done

if [[ "$MODULE_WAS_LOADED" != "true" ]]; then
    rmmod msr
fi
EOF

    chmod 755 /usr/local/sbin/xmrig-msr-tune.sh

    cat > /etc/systemd/system/xmrig-msr-tune.service <<'EOF'
[Unit]
Description=Reglage MSR RandomX pour XMRig (prefetchers desactives)
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/xmrig-msr-tune.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

    systemctl daemon-reload

    # || true : une optimisation de perf ne doit jamais faire échouer
    # toute l'installation. Sans ça, "systemctl enable --now" qui échoue
    # (ex: CPU non-Intel avant l'ajout du contrôle ci-dessus, ou noyau
    # restreignant l'accès aux MSR) tue le script entier via set -e,
    # avant même d'atteindre le "warn" cense gérer cet échec juste après.
    systemctl enable --now xmrig-msr-tune.service || true

    systemctl is-active --quiet xmrig-msr-tune.service \
        || warn "xmrig-msr-tune inactif (CPU non géré, ou noyau restreignant l'accès aux MSR) : XMRig fonctionnera, juste avec un hashrate un peu plus faible."
}

