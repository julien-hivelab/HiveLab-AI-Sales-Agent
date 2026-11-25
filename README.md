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

La limite pilote côté serveur est de 36 tentatives Brave, 30 candidats retenus et
30 pages d'enrichissement par AgentRun. Les compteurs persistants empêchent les
redélivrances et traitements concurrents de dépasser ces plafonds. Brave reste
désactivé. La conservation est refusée par défaut : une politique
`SourceRetentionPolicy` doit être créée et approuvée avec une référence d'audit et
une durée pour chaque catégorie applicable : URL, titre, extrait, empreinte,
contenu de page, faits, signaux, preuves, données d'entreprise, métadonnées
techniques et audit. Aucune durée autorisée n'est fournie par défaut; valider
d'abord les conditions du fournisseur.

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

## Tests et qualité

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
`S2_CELERY_INTEGRATION=1` et un broker/result backend Redis accessible. Le test
isolé de crash worker utilise `S2_CELERY_CRASH_INTEGRATION=1`, le projet Compose,
un Redis temporaire et un worker de test distinct; il ne doit jamais interrompre
le worker applicatif.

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
- Aucun LLM, email, contact personnel ou traitement `outreach` n'est exécuté.
- La détection des signaux est déterministe et peut manquer des formulations
  implicites; les cas ambigus doivent rester non vérifiés ou être écartés.
