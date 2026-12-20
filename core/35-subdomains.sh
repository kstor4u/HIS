###############################################################################
#                  SOUS-DOMAINES DES SERVICES (UN OU PLUSIEURS NOMS)            #
###############################################################################

# Chaque service exposé par SWAG a une variable *_SUBDOMAIN qui accepte UN OU PLUSIEURS noms séparés par
# des espaces (ou des virgules) : IMMICH_SUBDOMAIN="photos photo".
#   - le PREMIER nom est le nom principal (liens, configuration interne : Nextcloud, Collabora, MX du mail...) ;
#   - tous les noms reçoivent un enregistrement DNS, figurent dans le certificat Let's Encrypt et dans le
#     server_name nginx de SWAG.
# Après normalisation, la variable d'origine ne contient plus que le nom principal (le reste du code
# n'a donc pas changé) ; la liste complète est dans SUBDOMAIN_ALL[<variable>].

SUBDOMAIN_VARS="NEXTCLOUD_SUBDOMAIN SYNCIN_SUBDOMAIN IMMICH_SUBDOMAIN JELLYFIN_SUBDOMAIN COLLABORA_SUBDOMAIN ONLYOFFICE_SUBDOMAIN MAIL_SUBDOMAIN NODE_SUBDOMAIN NTFY_SUBDOMAIN HOMEPAGE_SUBDOMAIN PORTAL_SUBDOMAIN AUTH_SUBDOMAIN MAPS_SUBDOMAIN HOMEASSISTANT_SUBDOMAIN KUMA_SUBDOMAIN AI_SUBDOMAIN PROXUI_SUBDOMAIN"
declare -gA SUBDOMAIN_ALL=()      # variable -> "nom1 nom2 ..."
declare -gA SUBDOMAIN_RAW=()      # variable -> valeur saisie (pour le fichier de réponses généré)
SUBDOMAINS_NORMALIZED=false

normalize_subdomains() {

    [[ "$SUBDOMAINS_NORMALIZED" != "true" ]] || return 0

    local v raw
    local -a names

    for v in $SUBDOMAIN_VARS; do
        raw="${!v-}"
        SUBDOMAIN_RAW["$v"]="$raw"
        raw="${raw//,/ }"
        read -r -a names <<< "${raw,,}"
        SUBDOMAIN_ALL["$v"]="${names[*]:-}"
        printf -v "$v" '%s' "${names[0]:-}"
    done

    SUBDOMAINS_NORMALIZED=true
}

# Noms (un par ligne) d'une variable de sous-domaine.
sd_all() {
    local n
    for n in ${SUBDOMAIN_ALL[$1]:-}; do printf '%s\n' "$n"; done
}

# Noms complets séparés par des espaces : cloud.exemple.fr alias.exemple.fr
sd_fqdns() {
    local n out=""
    for n in ${SUBDOMAIN_ALL[$1]:-}; do out+="${out:+ }${n}.${DOMAIN}"; done
    printf '%s' "$out"
}

# Noms (relatifs à DOMAIN) servis par SWAG pour les services ACTIFS : certificat, DNS, zone.
# $1 = "zone" ajoute les noms publiés dans la zone DNS sans être dans le certificat (Homepage).
subdomain_hosts() {

    local mode="${1:-cert}"

    [[ "${ENABLE_PORTAL:-false}" == "true" ]]    && sd_all PORTAL_SUBDOMAIN
    sd_all NEXTCLOUD_SUBDOMAIN
    sd_all SYNCIN_SUBDOMAIN
    sd_all IMMICH_SUBDOMAIN
    [[ "${ENABLE_JELLYFIN:-false}" == "true" ]]   && sd_all JELLYFIN_SUBDOMAIN
    [[ "${ENABLE_COLLABORA:-false}" == "true" ]]  && sd_all COLLABORA_SUBDOMAIN
    [[ "${ENABLE_ONLYOFFICE:-false}" == "true" ]] && sd_all ONLYOFFICE_SUBDOMAIN
    [[ "${ENABLE_MAIL:-false}" == "true" ]]       && sd_all MAIL_SUBDOMAIN
    [[ "${ENABLE_NODE:-false}" == "true" ]]       && sd_all NODE_SUBDOMAIN
    [[ "${ENABLE_MONITOR:-false}" == "true" && "${MONITOR_NTFY:-false}" == "true" ]] && sd_all NTFY_SUBDOMAIN
    [[ "${ENABLE_AUTH:-false}" == "true" ]]       && sd_all AUTH_SUBDOMAIN
    [[ "${ENABLE_MAPS:-false}" == "true" ]]       && sd_all MAPS_SUBDOMAIN
    # Services LAN par défaut : publiés seulement si leur sous-domaine est rempli dans le fichier de réponses.
    [[ "${ENABLE_DOCKER:-false}" == "true" && "${ENABLE_HOMEASSISTANT:-false}" == "true" ]] && sd_all HOMEASSISTANT_SUBDOMAIN
    [[ "${ENABLE_MONITOR:-false}" == "true" && "${MONITOR_KUMA:-false}" == "true" ]] && sd_all KUMA_SUBDOMAIN
    [[ "${ENABLE_AI:-false}" == "true" ]]         && sd_all AI_SUBDOMAIN
    [[ "${ENABLE_PROXUI:-false}" == "true" ]]     && sd_all PROXUI_SUBDOMAIN
    if [[ "$mode" == "zone" && "${ENABLE_MONITOR:-false}" == "true" ]]; then
        sd_all HOMEPAGE_SUBDOMAIN
    fi
    # Applis web (section « webapps ») : leurs sous-domaines de DOMAIN ; WEBAPPS_SKIP=true pour les services seuls.
    if [[ "${WEBAPPS_SKIP:-false}" != "true" ]] && declare -F webapps_cert_hosts > /dev/null; then
        webapps_cert_hosts
    fi
    return 0
}

# Noms COMPLETS attendus dans le certificat (hors DOMAIN lui-même), un par ligne : sous-domaines + domaines des applis web.
subdomain_all_fqdns() {
    local h
    while IFS= read -r h; do [[ -n "$h" ]] && printf '%s.%s\n' "$h" "$DOMAIN"; done < <(subdomain_hosts cert | awk '!s[$0]++')
    if declare -F webapps_extra_domains_csv > /dev/null; then
        webapps_extra_domains_csv | tr ',' '\n' | awk 'NF'
    fi
    return 0
}

# Même liste, séparée par des virgules (variable SUBDOMAINS de SWAG).
subdomain_hosts_csv() {
    subdomain_hosts cert | awk '!s[$0]++' | paste -sd, -
}

# Refuse un nom invalide ou utilisé par deux services (nginx et le certificat ne s'en sortiraient pas).
validate_subdomains() {

    local v n owner
    local -A used=()

    for v in $SUBDOMAIN_VARS; do
        for n in ${SUBDOMAIN_ALL[$v]:-}; do
            [[ "$n" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] \
                || die "${v} : « ${n} » n'est pas un sous-domaine valide (lettres minuscules, chiffres et tirets ; un seul niveau, sans point)."
            owner="${used[$n]:-}"
            if [[ -n "$owner" && "$owner" != "$v" ]]; then
                die "Le sous-domaine « ${n} » est utilisé par deux services (${owner} et ${v}) : chaque nom ne peut servir qu'à un service."
            fi
            used["$n"]="$v"
        done
    done

    [[ -n "${SUBDOMAIN_ALL[NEXTCLOUD_SUBDOMAIN]:-}" && -n "${SUBDOMAIN_ALL[SYNCIN_SUBDOMAIN]:-}" && -n "${SUBDOMAIN_ALL[IMMICH_SUBDOMAIN]:-}" ]] \
        || die "NEXTCLOUD_SUBDOMAIN, SYNCIN_SUBDOMAIN et IMMICH_SUBDOMAIN ne peuvent pas être vides."
    return 0
}

# État des sous-domaines : ce que le fichier de réponses demande, ce que DNS et Let's Encrypt en font.
# Lecture seule : ./install.sh --run subdomains_status
#   1. tableau service -> noms (actif / service désactivé) ;
#   2. contrôle DNS de chaque nom (un A vers l'IP publique, pas d'AAAA) ;
#   3. comparaison avec les noms RÉELLEMENT présents dans le certificat de SWAG.
subdomains_status() {

    normalize_subdomains

    local v n state san in_cert
    local -a missing=() extra=() wanted=()
    local -A active=()

    while IFS= read -r n; do [[ -n "$n" ]] && active["$n"]=1; done < <(subdomain_hosts cert | awk '!s[$0]++')
    local -a all_fq=()
    mapfile -t all_fq < <(subdomain_all_fqdns)

    info "Sous-domaines de ${DOMAIN} (fichier de réponses, section « sous_domaines ») :"
    for v in $SUBDOMAIN_VARS; do
        [[ -n "${SUBDOMAIN_ALL[$v]:-}" ]] || { printf '  %-24s %s\n' "$v" "(vide : non exposé)"; continue; }
        state="actif"
        for n in ${SUBDOMAIN_ALL[$v]}; do [[ -n "${active[$n]+x}" ]] || state="service désactivé : ignoré"; done
        printf '  %-24s %-30s %s\n' "$v" "${SUBDOMAIN_ALL[$v]}" "$state"
    done

    wanted=("$DOMAIN" "${all_fq[@]}")

    if declare -F webapp_dns_check > /dev/null; then
        info "Contrôle DNS des ${#wanted[@]} noms attendus dans le certificat..."
        webapp_dns_check "${wanted[@]}" || warn "DNS : corrige les noms ci-dessus avant de (ré)émettre le certificat (un seul nom faux bloque tout)."
    fi

    pct status "$SWAG_ID" > /dev/null 2>&1 || { warn "CT SWAG ${SWAG_ID} absent : comparaison avec le certificat impossible."; return 0; }
    san="$(pct exec "$SWAG_ID" -- docker exec swag openssl x509 -noout -ext subjectAltName \
            -in "/config/etc/letsencrypt/live/${DOMAIN}/fullchain.pem" 2> /dev/null | grep -o 'DNS:[^, ]*' | sed 's/^DNS://' | sort -u || true)"
    if [[ -z "$san" ]]; then
        warn "Aucun certificat Let's Encrypt lisible pour ${DOMAIN} dans SWAG : ./install.sh --run check_letsencrypt (cause) puis repair_swag_subdomains."
        return 0
    fi

    for n in "${wanted[@]}"; do
        in_cert=false
        grep -qxF "$n" <<< "$san" && in_cert=true
        [[ "$in_cert" == "true" ]] || missing+=("$n")
    done
    for n in $san; do
        [[ "$n" == "$DOMAIN" ]] && continue
        printf '%s\n' "${wanted[@]}" | grep -qxF "$n" || extra+=("$n")
    done

    if (( ${#missing[@]} == 0 )); then
        info "Certificat : tous les noms attendus y figurent ($(wc -w <<< "$san") noms)."
    else
        warn "Certificat : noms attendus ABSENTS du certificat : ${missing[*]}"
        warn "-> ./install.sh --run repair_swag_subdomains (met à jour SWAG et redemande le certificat ; limite Let's Encrypt : 5 certificats identiques par semaine)."
    fi
    (( ${#extra[@]} == 0 )) || info "Noms encore dans le certificat mais plus demandés (sans gravité, retirés à la prochaine réémission) : ${extra[*]}"
    return 0
}
