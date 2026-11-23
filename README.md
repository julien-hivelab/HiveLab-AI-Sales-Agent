# Hive Lab AI Sales Agent — Sprint 1

Fondations techniques d’une application Django de prospection B2B pour Hive Lab,
intégrateur Odoo en Belgique. Le périmètre de départ est la Wallonie et Bruxelles.

## Architecture

- `backend/config` centralise les paramètres Django, les URLs et la configuration Celery.
- `backend/apps` sépare les entreprises, campagnes, sources, signaux, qualifications,
  exécutions agent et API.
- Les services métier isolent la déduplication et la qualification des modèles et vues.
- PostgreSQL est utilisé sous Docker Compose. SQLite reste disponible pour travailler
  et tester localement sans service externe.
- L’API utilise l’authentification de session Django et refuse l’accès métier sans
  utilisateur authentifié. Seul `/api/health/` est public.
- Les modules `contacts`, `enrichment`, `outreach`, `integrations` et `compliance`
  sont des points d’extension documentés, sans intégrations actives.

## Prérequis

- Python 3.12+
- Docker avec Docker Compose (pour le démarrage conteneurisé)
- PowerShell ou un terminal compatible

## Configuration locale

Depuis `backend/`, installer le projet et les outils de développement :

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Sans variable `DB_ENGINE=postgresql`, Django utilise SQLite dans `backend/db.sqlite3`.
Pour PostgreSQL/Docker, créer le fichier `.env` à partir de `.env.example`, puis
remplacer les valeurs de démonstration par des secrets locaux.
Les variables `.env` ne sont pas chargées automatiquement en installation locale :
les définir dans l'environnement du processus pour utiliser PostgreSQL. Une valeur
`DB_ENGINE` inconnue provoque une erreur. La configuration de production exige
explicitement `DB_ENGINE=postgresql` et un `DJANGO_SECRET_KEY` différent des
valeurs d'exemple.

## Démarrage avec Docker Compose

À la racine du projet :

```powershell
Copy-Item .env.example .env
# Modifier les valeurs secrètes locales dans .env avant le démarrage.
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure/docker-compose.yml up --build
```

L’API est exposée sur <http://localhost:8000>. Le service API applique les migrations
au démarrage. Compose impose PostgreSQL pour l'API et le worker, et PostgreSQL
conserve ses données dans le volume `postgres_data`. Compose utilise le serveur de
développement Django; il n'est pas une configuration de déploiement production.

## Migrations et campagnes

Depuis `backend/` après activation de l’environnement virtuel :

```powershell
python manage.py migrate
python manage.py seed_campaigns
```

`seed_campaigns` est idempotente et initialise les segments `odoo`, `retail` et
`industry`, sans modifier les campagnes déjà présentes. En mode Compose :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure/docker-compose.yml exec api python manage.py seed_campaigns
```

## Orchestration de découverte

Le worker consomme les queues `discovery` et `research`; aucune tâche `outreach`
n'est lancée. Le mode `simulated`, activé par défaut, utilise uniquement les
fournisseurs synthétiques. Le mode `configured` utilise les fournisseurs configurés;
la recherche Brave et l'enrichissement de sites restent soumis à leurs activations
et autorisations explicites.

Depuis la racine du dépôt, lancer une exécution asynchrone :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure/docker-compose.yml exec api python manage.py orchestrate_discovery --campaign odoo retail industry --region wallonia brussels --limit 50 --sources discovery web_search website signals --mode simulated
```

Ajouter `--dry-run` pour ne créer ni modifier aucune entreprise, unité,
provenance ou signal. Consulter ou reprendre une exécution avec son UUID :

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure/docker-compose.yml exec api python manage.py orchestrate_discovery --status <RUN_ID>
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure/docker-compose.yml exec api python manage.py orchestrate_discovery --resume <RUN_ID>
```

## Tests et qualité

Depuis `backend/` :

```powershell
pytest
ruff check .
ruff format --check .
```

Les tests utilisent des données synthétiques et aucun appel réseau réel. Sans
configuration PostgreSQL, pytest utilise SQLite; avec les variables PostgreSQL, il
crée une base de test et l'utilisateur PostgreSQL doit disposer de ce droit. Les
tests Redis/Celery de bout en bout sont activés avec `S2_CELERY_INTEGRATION=1` et un
broker/result backend Redis accessibles; ils consomment uniquement `discovery` et
`research`.

Le test de crash réel est activé séparément avec `S2_CELERY_CRASH_INTEGRATION=1`.
Il nécessite le projet Compose actif, `.env`, un Redis temporaire nommé
`hivelab-audit-redis` sur le réseau `hivelab-sales-agent_default`, exposé en loopback
sur un port autre que `6379`, ainsi qu'un proxy loopback vers PostgreSQL pour que le
venv Windows puisse créer sa base de test. Le test démarre et interrompt uniquement
ses propres conteneurs worker; les délais de visibilité et de bail sont raccourcis
dans ce test isolé.

Les migrations de contraintes refusent les données existantes non conformes : par
exemple, un numéro BCE non normalisé ou une version de scoring égale à zéro doit
être corrigé avant `migrate`. Le service `CompanyService` valide le numéro BCE
et sa clé. Les écritures ORM directes contournent les validateurs Django : la base
vérifie la forme canonique et l'unicité, mais pas la clé de contrôle BCE.
Un signal exige une URL HTTP(S) directe sur son `SourceRecord` et ne peut pas
référencer une source rattachée à une autre entreprise. Une source sans entreprise
reste autorisée. Ces règles sont protégées en base, y compris lors de modifications
ultérieures de la source; l'accessibilité réelle de l'URL n'est pas vérifiée.

## Endpoints

| Méthode | Endpoint | Accès |
| --- | --- | --- |
| GET | `/api/health/` | Public, vérifie PostgreSQL/SQLite |
| GET | `/api/campaigns/` | Authentifié, filtres et pagination |
| GET | `/api/companies/` | Authentifié, filtres, recherche et pagination |
| GET | `/api/companies/{id}/` | Authentifié |
| GET | `/api/qualifications/` | Authentifié, filtres et pagination |
| GET | `/api/agent-runs/` | Authentifié, filtres et pagination |

L’authentification choisie est la session Django, adaptée à un dashboard web sur
origine de confiance et compatible avec la protection CSRF Django. En développement,
`python manage.py createsuperuser` puis `/admin/login/` permettent de créer une
session. Il n'existe pas encore d'endpoint de connexion dédié au dashboard.
Le cookie CSRF est HttpOnly : un futur frontend devra récupérer le jeton depuis
une page ou un mécanisme CSRF prévu à cet effet, et non depuis le cookie.

## Limites du Sprint 1

Aucune connexion réelle BCE/fournisseur, collecte, appel IA, envoi d’email ou
synchronisation Odoo n’est activée. Aucune création publique de prospect n’est
exposée. L’envoi des premiers emails devra rester bloqué derrière une approbation
humaine dans un sprint ultérieur.

## Prochaines étapes

1. Définir les sources de données et leurs règles de licence/conservation.
2. Implémenter l’enrichissement avec traçabilité et contrôles de conformité.
3. Ajouter le scoring versionné et son historique.
4. Construire le workflow d’approbation humaine avant tout envoi.
5. Ajouter des adaptateurs testables pour Odoo et les fournisseurs retenus.
