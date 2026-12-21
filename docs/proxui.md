# ProxUI

ProxUI est l'interface centrale de gestion du nœud Proxmox. HIS reste le moteur
d'installation et de configuration des services ; l'intégration qui permettra à
ProxUI de déclencher des opérations HIS de façon contrôlée est une étape distincte.

## Installation par HIS

Dans le fichier de réponses HIS :

```json
"ENABLE_PROXUI": "keep",
"PROXUI_SUBDOMAIN": "proxui"
```

Le déploiement crée le CT LXC non privilégié 114 (2 vCPU, 4 Gio RAM, 24 Gio disque),
installe Docker Compose et déploie la stack ProxUI depuis le dépôt
`kstor4u/ProxUI`. Le CT utilise `nesting=1`, sans montage du socket Docker de
l'hôte et sans privilèges root sur Proxmox.

L'accès est prévu via `https://proxui.<DOMAIN>`, derrière le CT SWAG. Il faut
que le DNS A du sous-domaine pointe vers l'IP publique et que SWAG puisse émettre
un certificat valide. Le port 8080 du frontend n'est publié que sur l'interface
réseau privée du CT ; MongoDB et l'API backend restent internes au réseau Compose.

## Premier démarrage

HIS génère deux secrets aléatoires indépendants dans
`/opt/proxui/source/backend/.env` : `SESSION_SECRET` et
`PROXOS_ENCRYPTION_KEY`. Le fichier est créé avec les permissions 0600.
Ils ne sont ni affichés dans le terminal, ni enregistrés dans le dépôt Git.

Au premier démarrage, `BOOTSTRAP_ADMIN_ENABLED=true` permet de créer le premier
compte administrateur. Dès que ce compte est créé, exécuter sur l'hôte Proxmox :

```bash
./install.sh --run proxui_bootstrap_disable
```

Cette commande désactive immédiatement la création initiale et recrée le backend.
Ne laisse pas le bootstrap activé après la création du compte.

## Opérations

```bash
./install.sh --run proxui_status
./install.sh --run proxui_update
./install.sh --run proxui_bootstrap_disable
```

Les sauvegardes Proxmox du CT incluent MongoDB et les données de l'application.
La clé `PROXOS_ENCRYPTION_KEY` doit être conservée dans une sauvegarde de secrets
séparée et protégée : sans elle, les jetons Proxmox chiffrés en base ne sont plus
récupérables.

## Limites de cette première intégration

- Le déploiement automatique par HIS est disponible sur un CT dédié.
- ProxUI communique avec Proxmox par API ; le token Proxmox doit être créé et
  ajouté dans l'interface avec les permissions minimales nécessaires.
- La création de VM/CT et les opérations Proxmox déjà présentes dans ProxUI
  restent soumises aux contrôles d'administration et aux journaux d'audit.
- Le catalogue de services HIS, le déclenchement sécurisé de scripts HIS et la
  configuration des services depuis ProxUI ne sont pas encore reliés. Ils
  nécessitent un adaptateur de tâches avec liste blanche, validation des
  paramètres, approbation explicite et suivi d'exécution. Aucun shell arbitraire
  n'est exposé à l'interface.
- L'installation sur un Docker Engine existant ou dans un CT/VM déjà en place
  n'est pas encore proposée par l'installateur ; le mode dédié est le chemin
  initialement pris en charge.
