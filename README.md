# Hive Lab AI Sales Agent — Sprint 2

Pipeline de découverte B2B pour la Wallonie et Bruxelles : import de données,
déduplication d'entreprises, recherche web, enrichissement de sites autorisés,
extraction de faits, détection de signaux et suivi des exécutions `AgentRun`.

Le fonctionnement par défaut est simulé. Le projet n'est pas autorisé ni validé
pour la prospection réelle : les fournisseurs, leurs droits d'utilisation et les
obligations de conservation doivent être vérifiés avant toute activation réelle.

## Architecture

- `backend/config` regroupe les paramètres Django, l'API et Celery.
- `backend/apps` sépare les entreprises, campagnes, sources, signaux, exécutions,
  services métier et endpoints.
- PostgreSQL est utilisé par les services Docker; SQLite reste disponible pour un
  développement local sans services externes.
- Le worker consomme `discovery` et `research`. `outreach` reste inutilisée.
- Les données de démonstration et les fournisseurs simulés sont déterministes. Les
  signaux simulés restent `unverified`; aucune recherche LLM ou tâche email n'est
  effectuée.

## Export Odoo CRM

L'intégration utilise l'API JSON-2 d'Odoo 19. Renseigner localement `ODOO_URL`,
`ODOO_API_KEY` et, si nécessaire, `ODOO_DATABASE` dans `.env`, sans partager ni
committer la clé. `ODOO_TEAM_ID`, `ODOO_SALES_USER_ID`, `ODOO_EMAIL_LANGUAGE`
et `ODOO_SIGNATURE` sont facultatifs. Les noms des étiquettes sont configurables
dans `.env.example` ; elles doivent être disponibles dans Odoo. L'export est
désactivé par défaut avec `ODOO_EXPORT_ENABLED=false`.

Après configuration et redémarrage du worker, tester la connexion en lecture
seule, sans créer de piste :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec -T worker python manage.py check_odoo_connection
```

Un utilisateur autorisé peut préparer jusqu'à 100 entreprises depuis React,
consulter les blocages et doublons, puis relire et modifier les brouillons.
Une revue humaine acceptée et une confirmation explicite sont nécessaires avant
création. Activer `ODOO_EXPORT_ENABLED` uniquement après autorisation. Les
sources sont conservées séparément des hypothèses ; aucun email n'est envoyé.
En cas de résultat Odoo incertain, la réconciliation ne crée pas une deuxième
piste ; une vérification humaine peut rester nécessaire. Voir
[l'interface commerciale](frontend/README.md) pour le suivi des lots.

## Prérequis et installation Windows

- Python 3.12 ou ultérieur.
- Docker Desktop et Docker Compose pour l'environnement PostgreSQL/Redis.
- PowerShell.

À la racine du dépôt, créer l'environnement avec Python 3.12 ou ultérieur
(adapter `-3.12` à la version installée) puis utiliser son interpréteur
explicitement pour toutes les commandes Python :

```powershell
py -3.12 -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -e "backend[dev]"
.\backend\.venv\Scripts\python.exe -m django --version
```

Dans VS Code, sélectionner `backend\.venv\Scripts\python.exe` comme interpréteur
du workspace. Ne pas modifier les paramètres globaux. Les commandes de ce README
utilisent toujours cet interpréteur; dans un conteneur, utiliser le Python du
conteneur.

Le projet accepte Python `>=3.12`. Lors de la validation S2-10, l'environnement
Windows utilisait Python 3.13.9 et Docker Python 3.12.16; les deux satisfont cette
contrainte. Les dépendances de `pyproject.toml` sont des plages de versions, pas un
verrouillage exact. La comparaison de cette validation a également relevé
`redis-py` 8.1.0 dans le venv et 8.2.0 dans Docker. Aucun changement de version n'a
été appliqué pour cette seule différence. Pour reproduire strictement un
environnement, maintenir un lockfile ou des contraintes générées et comparer les
versions du venv et du conteneur avant les validations.

## Configuration et migrations

Sans `DB_ENGINE=postgresql`, Django utilise `backend\db.sqlite3`. Toute valeur
`DB_ENGINE` inconnue est refusée; la configuration de production exige PostgreSQL
et un secret non-exemple. Compose charge `.env`; une exécution Django locale ne le
charge pas automatiquement. Définir les variables requises dans l'environnement
du processus local ou exécuter les commandes dans les services Compose.

Pour le développement local :

```powershell
Copy-Item .env.example .env
# Remplacer les valeurs de démonstration par des valeurs locales.
.\backend\.venv\Scripts\python.exe backend\manage.py migrate
.\backend\.venv\Scripts\python.exe backend\manage.py check
.\backend\.venv\Scripts\python.exe backend\manage.py seed_campaigns
```

`seed_campaigns` initialise les campagnes `odoo`, `retail` et `industry` sans
écraser leurs paramètres personnalisés. Les taxonomies et mots-clés sont
configurables sur chaque campagne; les catégories de signaux personnalisées sont
conservées lors du réensemencement.

Vérifier que les migrations correspondent aux modèles :

```powershell
.\backend\.venv\Scripts\python.exe backend\manage.py makemigrations --check --dry-run
```

## Démarrage Docker

À la racine, créer puis renseigner `.env`. Le nom de projet Compose est toujours
`hivelab-sales-agent` :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml up --build -d
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml ps
```

L'API est disponible sur <http://localhost:8000>. Le service API applique les
migrations à son démarrage. PostgreSQL conserve ses données dans le volume
`postgres_data`; ne pas utiliser `down -v` pour un arrêt ordinaire.
La commande Compose utilise le serveur Django de développement, pas une
configuration de déploiement.

## Interface de revue commerciale S2-P17

L'interface React/Vite utilise l'API Django, PostgreSQL et l'authentification
par session Django. Les appels passent par le proxy Vite sur la même origine ;
le jeton CSRF est fourni par l'API et les cookies restent HttpOnly. Aucun secret
de fournisseur n'est envoyé au navigateur. Les services de ce profil sont
réservés au développement local, pas à une exposition publique.

Depuis la racine du dépôt, après avoir configuré `.env` :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml up -d postgres redis
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml --profile frontend run --rm --no-deps api-dev python manage.py migrate
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml --profile frontend up -d --build worker api-dev frontend
```

Ouvrir <http://localhost:5173>. La première utilisation peut télécharger l'image
Node et les dépendances npm. Le frontend et l'API de développement écoutent
uniquement sur la machine locale, respectivement sur les ports 5173 et 8001.
Les dépendances Node utilisent un volume distinct ; ne pas supprimer le volume
PostgreSQL. Le code backend est monté dans `api-dev` ; ce service ne remplace ni
ne redéploie le service `api` existant.

Se connecter avec un compte Django **staff** via le lien de connexion. Il faut
les permissions `companies.view_company`, `discovery.view_discoverycandidate` et
`discovery.view_prospectllmanalysis` pour consulter les données, et
`discovery.change_discoverycandidate` pour enregistrer des revues et lancer une découverte. Un
superutilisateur possède ces permissions. Si aucun compte n'existe, en créer un
interactivement sans mettre de mot de passe dans une commande :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml --profile frontend run --rm --no-deps api-dev python manage.py createsuperuser
```

La liste contient les candidats `persisted-website-facts` encore dans leur période
de conservation. Le nombre d'entreprises est celui des enregistrements Company ;
les répartitions par région et par campagne concernent les candidats visibles.
La campagne est un segment de qualification et **pas** un secteur d'activité
établi. Le fit affiché est celui enregistré sur le candidat, pas nécessairement
celui d'une réévaluation ultérieure. Les nombres de faits et d'hypothèses
proviennent de la dernière analyse v2.1 ; un tiret signifie qu'elle manque.
Les fiches plus anciennes restent consultables dans Django Admin.

Les décisions commerciales sont enregistrées séparément des statuts historiques
de découverte et des analyses IA : chaque événement garde l'utilisateur,
l'horodatage, la note et l'état complet de la revue. La confirmation du lien
BCE/site est une déclaration humaine attachée à l'URL courante, non une
vérification automatique ; elle redevient non vérifiée si cette URL change.
Les hypothèses IA et les extraits observés restent distincts et nécessitent une
validation humaine. Aucune action commerciale n'est créée automatiquement.

### Discovery

La page Discovery lance des tâches Celery indépendantes du navigateur et affiche
leur progression. Le mode **simulation** utilise des entreprises, pages et
analyses fictives, identifiées dans Prospects et exclues du dashboard réel ; il
ne contacte ni sites externes ni Ollama. Le mode **réel** nécessite une
confirmation explicite et un worker disponible sur les queues `discovery` et
`research`.

Le worker monte l'archive BCE en lecture seule. Par défaut, Compose utilise
`KboOpenData_0555_2026_11_25_Full.zip` à la racine ; `BCE_ARCHIVE_HOST_PATH`
permet de choisir une autre archive dans `.env`. Le worker utilise Ollama avec
`LLM_PROVIDER` et `LLM_MODEL` configurables ; ses valeurs par défaut Compose
sont respectivement `ollama` et `qwen3.6:latest`. `LLM_OLLAMA_BASE_URL` doit
désigner l'hôte local ou une adresse IP privée du réseau local. Le provider
payant est interdit pour cette découverte.

La sélection BCE est indépendante des campagnes : par défaut, tous les secteurs
sont admissibles. Pour préparer le pilote demandé, sélectionner explicitement le
profil « Pilote 100 », les trois campagnes, Wallonie et Bruxelles, et 100
entreprises. Ce profil sélectionne 35 retail, 35 wholesale et 30 industry ;
chaque entreprise est ensuite évaluée pour toutes les campagnes choisies.
Les entreprises déjà enregistrées sont exclues par prudence. Le
profil persistant S2-P18 partage entre ses exécutions un maximum de 100
entreprises, 300 pages et 600 requêtes HTTP, avec au plus trois pages par
entreprise. Son budget ne se réinitialise pas automatiquement.

L'évaluation S2-P19 sépare le potentiel par campagne, la qualité des
informations et l'intention d'achat. Une analyse locale produit des hypothèses
pour l'ensemble des campagnes sélectionnées lorsque les extraits exploitables
et leur conservation le permettent ; elle ne confirme ni un besoin ni un lien
BCE/site. Les solutions proposées par campagne sont définies dans
`backend/apps/discovery/llm/campaign_capabilities.json`. Les anciennes analyses
et décisions restent consultables.

Le mode réel est un **prototype local en DEBUG** : il ne déclare pas les droits
de réutilisation BCE ni les conditions des sites comme approuvés. Les contrôles
de conservation, d'identité, de domaines, de robots et les plafonds restent
applicables. Un échec arrête l'exécution et est affiché ; il ne relance pas
automatiquement les appels réseau. Après interruption d'un worker, examiner
une exécution éventuellement restée en cours avant d'en relancer une. Aucune
API payante, aucun email, outreach ou création CRM n'est utilisé.

Validation :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml --profile test run --rm --no-deps test pytest apps/tests
Set-Location frontend
npm ci
npm test
npm run build
Set-Location ..
```

## Import BCE local

Seuls des fichiers locaux dont la provenance et les droits sont connus doivent
être importés. Le format accepté et les colonnes sont définis par le service
`import_bce_csv`. Utiliser d'abord un aperçu sans écriture :

```powershell
.\backend\.venv\Scripts\python.exe backend\manage.py import_bce_csv .\data\synthetic_bce.csv --dry-run
```

Importer ensuite le fichier autorisé avec un identifiant stable de source :

```powershell
.\backend\.venv\Scripts\python.exe backend\manage.py import_bce_csv .\data\synthetic_bce.csv --source-id bce-synthetic-2026 --source-date 2026-01-15 --batch-size 100
```

Le chemin ci-dessus est un exemple : le dépôt ne fournit pas de copie réelle de la
BCE. L'import valide les numéros BCE, traite les fichiers par lots, conserve la
provenance et déduplique les réimports. `--resume` reprend l'import échoué du même
fichier; `--limit` borne les lignes traitées.

## Recherche, enrichissement et signaux

`discover_prospects` utilise la source d'entreprises simulée locale :

```powershell
.\backend\.venv\Scripts\python.exe backend\manage.py discover_prospects --campaign odoo retail industry --region wallonia brussels --limit 50 --dry-run
```

La recherche web simulée produit des résultats non vérifiés, conservés comme
candidats traçables; elle ne crée pas d'entreprise ni de signal. Consultez et
traitez les candidats dans Django Admin (`/admin/discovery/discoverycandidate/`).
Ils peuvent être acceptés, rejetés ou marqués ambigus. L'acceptation réutilise un
rapprochement fiable ou crée une entreprise seulement après action humaine.
L'enrichissement n'accède qu'aux pages permises par la configuration et les
garde-fous HTTP/SSRF. La détection déterministe transforme les faits exploitables
en signaux avec extrait, règle, source et statut de vérification. Une URL valide
ou un extrait de résultat de recherche ne constitue pas à lui seul une preuve
vérifiée.

La calibration Brave préparée est limitée côté serveur à 6 tentatives au total,
20 résultats par requête, 120 résultats bruts et 15 candidats. La pagination et
l'enrichissement automatique sont désactivés. Le compteur partagé entre AgentRuns
réserve chaque tentative avant l'appel; une erreur ou une réponse incertaine
consomme donc aussi le plafond et le budget. Ces plafonds ne sont pas réinitialisés
par une redélivrance Celery ou une seconde commande.

Brave reste désactivé dans Compose et aucune autorisation de conservation n'est
présumée. Une politique `SourceRetentionPolicy` doit être approuvée avec une
référence et des durées déterminées pour les URL, titres, extraits, empreintes et
métadonnées concernés. En plus de cette politique, l'activation exige une
confirmation contractuelle explicite et une référence non secrète dans
`BRAVE_SEARCH_RESULT_STORAGE_APPROVAL_REFERENCE`. Les valeurs par défaut de ces
paramètres sont bloquantes.

Le préflight exige aussi une offre sélectionnée, un prix confirmé, une référence de
tarif et un budget maximal suffisant. Les paramètres
`BRAVE_SEARCH_PRICE_PER_1000_USD` et `BRAVE_PILOT_MAX_BUDGET_USD` restent vides tant
que ces informations ne sont pas vérifiées. Le budget serveur réserve
conservativement le prix unitaire pour toutes les tentatives, y compris les appels
en erreur.

### Conditions Brave vérifiées le 25 novembre 2026

- Les [conditions d'utilisation de l'API](https://api-dashboard.search.brave.com/terms-of-service)
  définissent les sorties d'API comme « Search Results » (section 1.10). La
  section 3(b)(i) interdit de stocker, mettre en cache ou constituer une base de
  résultats, sauf stockage transitoire nécessaire au fonctionnement de
  l'application ou disposition contraire d'un bon de commande. La section
  3(b)(ii) interdit les œuvres dérivées des résultats. Les sections 3(b)(xiv) et
  13(c) imposent respectivement de cesser l'utilisation et d'effacer les copies à
  la fin du contrat.
- La [notice de confidentialité API](https://api-dashboard.search.brave.com/documentation/resources/privacy-notice)
  indique jusqu'à 90 jours pour les journaux de requêtes Brave, sous réserve
  d'obligations légales. Cette durée concerne les journaux conservés par Brave;
  elle n'autorise pas Hive Lab à conserver les URL, titres, extraits, résultats
  bruts ou données dérivées.
- Les conditions publiques ne confirment pas un droit de conserver les résultats
  pour revue humaine/CRM, ni de produire des signaux dérivés à cette fin. Le
  traitement de prospection B2B n'est pas explicitement clarifié; la section
  3(b)(xv) interdit notamment l'usage pour l'envoi massif de courriels non
  sollicités. L'usage reste bloqué jusqu'à clarification écrite adaptée au compte
  et au bon de commande.
- La [page tarifaire officielle](https://api-dashboard.search.brave.com/documentation/pricing)
  affiche un tarif public de 5 USD par 1 000 requêtes pour une offre Search; le
  plan actif, son applicabilité à ce compte, les crédits, taxes et éventuelles
  conditions d'entreprise n'ont pas été vérifiés. Le tarif effectif et le coût
  prévu sont donc **non confirmés**; aucun montant n'est enregistré comme budget
  approuvé. À titre purement illustratif, six appels facturés à ce tarif public
  représenteraient 0,03 USD avant crédits et taxes; ce chiffre n'est ni confirmé
  pour le compte ni utilisable comme budget approuvé.
- La documentation [Web Search](https://api-dashboard.search.brave.com/documentation/services/web-search)
  limite `count` à 20 résultats par page et `offset` à 9. `country=BE` et
  `search_lang` règlent le pays et la langue, pas la Wallonie ou Bruxelles : les
  termes géographiques des requêtes sont des indications de recherche, pas un
  filtre de localisation garanti.

Les six requêtes fixes sont préparées dans `pilot_queries.py`, deux par campagne :

| Campagne | Langue / cible de recherche | Requête |
| --- | --- | --- |
| Odoo | FR / Wallonie | `Odoo entreprise recrute développeur interne ("Wallonie" OR "Bruxelles") -consultant -intégrateur` |
| Odoo | NL / Bruxelles | `Odoo vacature interne ontwikkelaar bedrijf (Wallonië OR Brussel) -partner -consultant` |
| Retail | FR / Wallonie | `annonce entreprise ouverture nouveau magasin enseigne ("Wallonie" OR "Bruxelles") -emploi -immobilier` |
| Retail | NL / Bruxelles | `retail winkelopening nieuwe vestiging onderneming (Wallonië OR Brussel) (kassasysteem OR POS)` |
| Industry | FR / Wallonie | `projet RFID traçabilité production usine entreprise ("Wallonie" OR "Bruxelles") -prestataire -consultant` |
| Industry | EN / Bruxelles | `"manufacturing traceability project" company ("Wallonia" OR "Brussels") RFID -vendor -consultant` |

Après autorisation explicite seulement, confirmer d'abord par écrit les droits de
conservation et de dérivation, renseigner la politique approuvée, le tarif et le
budget. Mettre la clé API dans `.env`, puis mettre à jour dans la configuration
Compose des services API et worker les variables actuellement forcées :
`WEB_SEARCH_ENABLED=false`, `WEB_SEARCH_PROVIDER=simulated`,
`BRAVE_SEARCH_RESULT_STORAGE_APPROVED=false`,
`BRAVE_SEARCH_RESULT_STORAGE_APPROVAL_REFERENCE=""`,
`BRAVE_SEARCH_PRICE_CONFIRMED=false`, `BRAVE_SEARCH_PRICE_REFERENCE=""`,
`BRAVE_SEARCH_PRICE_PER_1000_USD=""` et `BRAVE_PILOT_MAX_BUDGET_USD=""`.
Ne modifier ces valeurs qu'après confirmation documentaire et autorisation
explicite. Exécuter ensuite :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml up -d --no-deps api worker
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py preflight_brave_pilot
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py run_brave_pilot --confirm-real
```

Le préflight doit être entièrement vert. `run_brave_pilot` exécute uniquement le
plan de six recherches et la persistance des candidats, sans découverte
d'entreprises, crawl, emails, outreach ni LLM. Cette procédure n'a pas été lancée
pendant la préparation.

La purge est en aperçu par défaut et couvre les candidats, les enregistrements
source, les signaux/preuves dérivés et, lorsque la provenance permet une
restauration sûre, les données BCE importées. Les suppressions sont traitées par
lots, protégées par un verrou PostgreSQL et consignées dans `RetentionPurgeRun`.
Les cas ambigus (provenance manquante ou données modifiées depuis l'import)
bloquent la purge concernée plutôt que de supprimer des données incertaines :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py purge_expired_source_data --dry-run
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py purge_expired_source_data --execute
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py preflight_brave_pilot
```

Le préflight ne fait aucune requête réseau. Il vérifie la configuration Brave, les
plafonds, les politiques approuvées, l'allowlist d'enrichissement, l'isolation des
queues sans `outreach` et un aperçu de purge. La tâche Celery Beat
`purge_expired_source_data_task` est opt-in (`RETENTION_PURGE_BEAT_ENABLED=false`
par défaut); n'activer Beat qu'après approbation des politiques et validation
opérationnelle. Une fois activé dans l'environnement voulu, lancer Beat comme
processus dédié :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec -e RETENTION_PURGE_BEAT_ENABLED=true api celery -A config beat --loglevel=INFO
```

## Lancer et suivre un AgentRun

Le mode simulé est le mode recommandé et n'appelle aucun fournisseur externe. Le
worker Docker consomme seulement `discovery` et `research`.

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py orchestrate_discovery --campaign odoo retail industry --region wallonia brussels --limit 50 --sources discovery web_search website signals --mode simulated
```

Ajouter `--dry-run` pour évaluer la découverte sans créer ou modifier d'entreprise,
d'unité, de provenance ou de signal :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py orchestrate_discovery --campaign odoo --region wallonia brussels --limit 50 --sources discovery web_search website signals --mode simulated --dry-run
```

Consulter l'état d'une exécution ou reprendre une exécution interrompue :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py orchestrate_discovery --status <RUN_ID>
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py orchestrate_discovery --resume <RUN_ID>
```

Une exécution terminée ne peut pas être reprise. La reprise utilise le registre
d'idempotence et les baux de tâches. Chaque prise de bail incrémente une génération
qui empêche un ancien propriétaire de compléter, faire échouer ou relancer la tâche
après qu'un nouveau propriétaire l'a reprise. Ce fencing applicatif est distinct
de la redélivrance Redis après perte d'acquittement.

### Lire les statistiques

Les étapes enregistrent séparément les candidats lus, filtrés, rejetés,
ambigus/doublons, entreprises créées ou mises à jour, unités, résultats web,
pages, faits, signaux, avertissements et erreurs. `ambiguous` peut se recouper
avec `rejected` lorsqu'une identité est insuffisante; les compteurs d'étapes sont
des mesures d'activité, pas nécessairement des catégories disjointes à sommer.
Une même observation réimportée met à jour son enregistrement; deux sources
distinctes gardent chacune leur provenance.

## Analyse LLM de prospects

L'analyse LLM utilise uniquement les diagnostics déjà persistés. Django assemble
les données BCE et les extraits exacts avec URL, date et statut de vérification.
Le contrat `commercial_hypotheses_v2_1` demande au modèle uniquement des
hypothèses, applications conditionnelles, questions, priorité et inconnues.
Il n'envoie ni codes NACE ni scores historiques au modèle; ceux-ci restent
disponibles dans les données conservées. Le HTML, les coordonnées de contact et
les adresses ne sont pas inclus dans le prompt. Les identifiants de faits,
applications et priorités sont validés structurellement.

Le fournisseur par défaut est `mock`. Les fournisseurs disponibles sont
`mock`, `ollama` (API native ou compatible OpenAI) et `openai_compatible`.
`LLM_OUTPUT_LANGUAGE` indique au modèle la langue des analyses (par défaut `en`;
par exemple `fr` ou `nl`). Les extraits source restent dans leur langue originale.
La langue est demandée au modèle, mais pas vérifiée automatiquement.
Ollama n'est jamais remplacé automatiquement par un fournisseur externe.
`LLM_OLLAMA_BASE_URL` utilise par défaut
`http://host.docker.internal:11434`, adapté si Ollama tourne sur le PC Windows
hôte de Docker. Pour une instance Ollama sur une autre machine du réseau local,
renseigner dans `.env` son URL privée, par exemple
`LLM_OLLAMA_BASE_URL=http://<IP_LAN>:11434` (remplacer `<IP_LAN>`, sans inscrire
l'adresse dans le dépôt). L'instance distante doit écouter sur une interface
accessible du réseau local et le pare-feu doit autoriser TCP/11434 depuis le PC
hôte; ne pas exposer l'API Ollama à Internet.
Les analyses et comparaisons sont enregistrées dans Django Admin sous
**Prospect LLM analyses**; chaque résultat garde son fournisseur, modèle, durée,
tokens, estimation de coût et références. Les candidats restent à valider par un
humain.

Une première validation sans réseau ni frais, stockée dans PostgreSQL :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml run --rm --no-deps api python manage.py analyze_prospects_llm --source-run-id 6e1102af-9ba1-4c19-bc66-e3541946ffb0 --provider mock --model mock-v1 --apply
```

Pour exécuter Ollama local, configurer `LLM_PROVIDER=ollama`, `LLM_MODEL`,
`LLM_OLLAMA_BASE_URL` et `LLM_OLLAMA_API_MODE=native` (ou
`openai_compatible`), puis ajouter `--live --apply`. La commande vérifie d'abord
que le modèle existe. Après avoir renseigné l'URL dans `.env`, tester d'abord
l'accès depuis Windows puis depuis un conteneur utilisant ce même fichier `.env` :

```powershell
$OllamaBaseUrl = Read-Host "URL Ollama, par exemple http://<IP_LAN>:11434"
Invoke-RestMethod -Uri "$($OllamaBaseUrl.TrimEnd('/'))/api/tags" -TimeoutSec 5

docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml run --rm --no-deps api python -c "import os,urllib.request; url=os.environ['LLM_OLLAMA_BASE_URL'].rstrip('/')+'/api/tags'; print(urllib.request.urlopen(url,timeout=5).read().decode())"
```

Le résultat `/api/tags` fournit les noms exacts à utiliser dans `LLM_MODEL` et
`--model`. `LLM_MAX_OUTPUT_TOKENS` borne la sortie à 2048 tokens par défaut,
dans la limite du plafond total par entreprise. Une sortie tronquée est signalée
comme échec et n'est pas enregistrée comme fiche valide. Avec l'API native,
`LLM_OLLAMA_THINK=false` demande la désactivation du raisonnement lorsque le
modèle le permet; `true` l'active et `auto` laisse le choix au modèle. Ce réglage
n'est pas transmis à l'API compatible OpenAI. Les durées de chargement, de
traitement du prompt et de génération sont conservées en nanosecondes lorsque
Ollama les fournit. La présence éventuelle d'un champ de raisonnement est
consignée sans stocker son contenu; Ollama ne fournit pas nécessairement un
décompte distinct de tokens de raisonnement.

Les extraits du site sont marqués `observed` et restent `unverified` tant qu'ils
n'ont pas été vérifiés. Les analyses et suggestions du modèle sont marquées
`inferred`; les informations manquantes sont `unknown`. La validation du JSON et
des références ne prouve pas qu'une affirmation découle réellement de l'extrait :
la revue humaine est indispensable. Aucun HTML brut n'est conservé.
Les diagnostics d'identité ambiguë bloquent l'analyse. Les extraits de cookies,
de stockage numérique et des pages historiques identifiées par leur URL sont
écartés; ce filtrage ne détecte pas nécessairement tous les textes historiques.
Les anciennes fiches restent consultables. La priorité, ses critères et toutes
les suggestions sont des appréciations du modèle, non des faits vérifiés.

Le profil `--local-prototype --pilot-s2-p12` du pilote BCE limite durablement
son propre budget à 5 entreprises, 3 pages par entreprise, 15 pages et
30 requêtes HTTP, robots.txt et redirections compris. Il ne réinitialise pas
les budgets précédents et conserve les restrictions techniques existantes.
Il n'établit pas l'acceptation de la licence BCE ni des conditions externes.
Le profil `--local-prototype --pilot-s2-p13 retail|wholesale|industry` utilise
trois budgets distincts et persistants, chacun borné à 10 entreprises,
30 pages et 60 requêtes HTTP, soit 180 requêtes au maximum au total. Il ne
réinitialise aucun budget précédent et ne modifie pas les contrôles robots/SSRF.
Le parcours évite les destinations finales déjà consultées, les pages de panier,
de connexion ou de compte et les liens PDF. Une identité ambiguë dans les
diagnostics empêche la création d'un candidat lors de la réévaluation; elle
doit être examinée humainement.
Lors de la réévaluation, `reassess_discovery_run --skip-existing-companies
--apply` évite de créer une seconde entrée pour une entreprise déjà candidate.
Pour analyser un candidat existant avec les diagnostics d'un nouveau pilote,
`analyze_prospects_llm --source-run-id <RUN_CANDIDAT> --evidence-run-id
<RUN_PREUVES>` réutilise le candidat et exige une correspondance BCE exacte
dans les diagnostics du nouveau run, sans nouvelle consultation web.

`requalify_prospects --run-id <RUN_SOURCE>` prévisualise une réévaluation
des extraits persistés sans appel HTTP; ajouter `--apply` l'enregistre dans un
run distinct et crée les candidats admissibles pour revue humaine, sous réserve
du budget de rétention. Les réexécutions pour la même version et le même seuil
retournent le résultat enregistré. Le barème S2-P14 est expérimental et n'est
pas comparable aux scores historiques; les extraits et l'association du site
à l'entité BCE restent à vérifier. Les motifs de filtrage et les contrôles
LLM ciblés ne remplacent pas une revue humaine.

Pour une API payante, configurer
`LLM_PROVIDER=openai_compatible`, `LLM_OPENAI_COMPATIBLE_BASE_URL` (URL HTTPS
incluant le préfixe API, par exemple `/v1`), `LLM_OPENAI_COMPATIBLE_API_KEY`,
`LLM_MODEL_PRICING_JSON` et `LLM_MAX_BUDGET_USD_PER_RUN`. Le JSON de prix doit
contenir les tarifs réels par modèle, en USD par million de tokens, sans valeur
par défaut inventée :

```text
{"openai_compatible:MODEL":{"input_usd_per_1m_tokens":"...","output_usd_per_1m_tokens":"..."}}
```

Une analyse externe exige **les deux** options `--live --authorize-paid` et
`--apply`. Le budget préflight réserve le coût maximal selon le plafond de tokens;
les usages et coûts sont ensuite journalisés à partir du fournisseur ou d'une
estimation conservatrice. Aucune répétition automatique n'est effectuée. Pour
comparer deux modèles sur les mêmes données persistées, ajouter
`--compare-provider` et `--compare-model`; aucune page d'entreprise n'est
reconsultée. Exemple de forme de commande, sans autoriser son exécution :

```powershell
python manage.py analyze_prospects_llm --source-run-id <RUN_ID> --provider ollama --model <OLLAMA_MODEL> --compare-provider openai_compatible --compare-model <EXTERNAL_MODEL> --live --authorize-paid --apply
```

Ne pas ajouter `--authorize-paid` avant d'avoir validé le modèle, les tarifs et le
plafond de budget. Anthropic et Gemini ne sont pas encore implémentés; ils pourront
être ajoutés comme adaptateurs au même contrat sans changer le schéma commun.

## Tests et qualité

L'image de test dédiée installe les extras `dev` de `backend\pyproject.toml`
une seule fois à sa construction. Elle exécute les tests contre PostgreSQL et
inclut Ruff. Depuis la racine du dépôt :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml --profile test build test
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml --profile test run --rm test
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml --profile test run --rm test ruff check .
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml --profile test run --rm test ruff format --check .
```

The test service mounts the current `backend` folder, so code edits need no
reinstallation; rebuild only when dependency manifests change. It uses the
existing PostgreSQL volume and creates/destroys only Django's isolated test
database.

Pour un environnement virtuel Windows local, les commandes restent disponibles :

Depuis la racine :

```powershell
.\backend\.venv\Scripts\python.exe -m pytest backend\apps\tests
.\backend\.venv\Scripts\python.exe -m ruff check backend
.\backend\.venv\Scripts\python.exe -m ruff format --check backend
```

Avec PostgreSQL, l'utilisateur doit pouvoir créer une base temporaire de test. Sans
configuration PostgreSQL, les tests locaux utilisent SQLite; les tests de
concurrence et de comportement PostgreSQL doivent être exécutés contre PostgreSQL.
Les tests Celery/Redis de bout en bout sont activés avec
`S2_CELERY_INTEGRATION=1` et des bases Redis dédiées, par exemple broker DB `14`
et result backend DB `15` dans le réseau Compose (`redis://redis:6379/14` et
`redis://redis:6379/15`). Le fixture refuse les bases de développement `0` et `1`
avant de démarrer le worker ou d'envoyer une tâche. Ne lancez pas ces tests opt-in
avec les URL Redis de développement. Le test isolé de crash worker utilise
`S2_CELERY_CRASH_INTEGRATION=1`, le projet Compose, un Redis temporaire et un worker
de test distinct; il ne doit jamais interrompre le worker applicatif.

### Repère de performance S2-10

Sur la base PostgreSQL temporaire de test, une mesure synthétique a inséré des
entreprises par lots de 500 puis les a lues avec une pagination de 20 éléments.
Une seule exécution a donné :

| Entreprises | Durée insertion + lecture | Débit observé | Requêtes SQL | Pages | Pic Python `tracemalloc` |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 0,041 s | 2 454/s | 8 | 5 | 0,15 MiB |
| 1 000 | 0,283 s | 3 534,5/s | 56 | 50 | 0,73 MiB |
| 10 000 | 4,655 s | 2 148,4/s | 560 | 500 | 2,15 MiB |

La reprise d'un bail expiré a pris 4,93 ms dans cette mesure. Ces chiffres
concernent l'insertion et la lecture paginée de lignes `Company`, pas une exécution
complète de découverte ni une capacité de production; `tracemalloc` ne mesure pas
la mémoire totale du processus. Le test d'import CSV séparé traite 25 000 lignes
synthétiques de façon incrémentale et vérifie un pic Python inférieur à 8 MiB.

## Diagnostic Celery et PostgreSQL

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml ps
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml logs --tail 100 api worker postgres redis
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec postgres pg_isready
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec redis redis-cli ping
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py check
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py showmigrations
```

Si PostgreSQL n'est pas `healthy`, vérifier d'abord les logs et la configuration
locale `.env`; ne pas supprimer son volume. Si Celery ne progresse pas, vérifier
que le worker est sain, que ses queues sont `discovery,research`, que Redis répond
`PONG`, puis consulter `--status <RUN_ID>` et les logs du worker. Un `AgentRun`
échoué doit être repris explicitement avec `--resume` après correction de la cause.
Ne pas relancer une découverte réelle comme méthode de diagnostic.

## API

| Méthode | Endpoint | Accès |
| --- | --- | --- |
| GET | `/api/health/` | Public, vérifie la base de données |
| GET | `/api/campaigns/` | Authentifié, filtres et pagination |
| GET | `/api/companies/` | Authentifié, filtres, recherche et pagination |
| GET | `/api/companies/{id}/` | Authentifié |
| GET | `/api/qualifications/` | Authentifié, filtres et pagination |
| GET | `/api/agent-runs/` | Authentifié, filtres et pagination |

L'authentification est basée sur les sessions Django. Les endpoints métier exigent
un utilisateur authentifié; `/api/health/` est le seul endpoint public. La création
publique de prospects, les contacts, les emails, l'IA et `outreach` ne sont pas
activés.

## Limites avant toute activation réelle

- Les fournisseurs externes, leurs conditions d'utilisation, licences et droits de
  conservation restent à valider.
- Aucun enrichissement réel ne doit être lancé avant activation explicite et
  autorisation des domaines.
- La simulation ne prouve ni l'exactitude d'une observation ni sa pertinence
  commerciale. Aucun signal simulé ne doit être interprété comme une preuve réelle.
- La simulation n'exécute aucun appel LLM réel, email ou traitement `outreach`.
- La détection des signaux est déterministe et peut manquer des formulations
  implicites; les cas ambigus doivent rester non vérifiés ou être écartés.
