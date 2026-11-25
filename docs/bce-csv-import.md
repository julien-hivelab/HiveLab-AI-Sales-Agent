# Import CSV BCE

La politique du pilote S2-P06 est définie dans
[HIVELAB-WEB-ACCESS-POLICY-001](./HIVELAB-WEB-ACCESS-POLICY-001.md).

## Limites du format

Le format synthétique accepté par `import_bce_csv` est un contrat **local**,
`hivelab-bce-synthetic-v1`; il ne décrit pas le format officiel BCE. Les fichiers
Open Data officiels doivent être passés avec le format `kbo-open-data-1.0.0`
décrit ci-dessous; ils ne sont jamais interprétés comme des fixtures synthétiques.

Le format est en CSV avec une ligne par entreprise ou par unité d'établissement.
Les lignes d'une même entreprise doivent être contiguës et répéter ses champs. Une
entreprise sans unité peut avoir une seule ligne et laisser les champs d'unité vides.
Les en-têtes sont insensibles à la casse et aux espaces périphériques; les colonnes
inconnues et les en-têtes dupliqués sont refusés afin d'éviter une interprétation
silencieuse d'un export non confirmé.

| Colonne synthétique | Correspondance visée (à confirmer sur une source autorisée) |
| --- | --- |
| `enterprise_number` | Identifiant BCE de l'entreprise; reste une chaîne, zéros initiaux conservés, checksum validé |
| `enterprise_name` | Dénomination de l'entreprise |
| `entity_type` | `legal_person`, `natural_person` ou `unknown`; seules les personnes morales sont candidates |
| `enterprise_status` | `active`, `inactive` ou `unknown`; valeur stockée comme booléen nullable |
| `enterprise_address` | Adresse du siège |
| `enterprise_postal_code` | Code postal du siège |
| `enterprise_region` | `wallonia`, `brussels`, `flanders` ou `unknown` |
| `enterprise_nace_codes` | Codes NACE séparés par des points-virgules, conservés comme chaînes |
| `establishment_number` | Identifiant d'unité d'établissement, chaîne de 10 chiffres |
| `establishment_status` | Statut d'activité de l'unité: `active`, `inactive` ou `unknown` |
| `establishment_address` | Adresse de l'unité |
| `establishment_postal_code` | Code postal de l'unité |
| `establishment_region` | Région de l'unité selon les valeurs ci-dessus |
| `establishment_nace_codes` | Codes NACE de l'unité séparés par des points-virgules |

Seuls `enterprise_number` et `enterprise_name` sont obligatoires dans l'en-tête;
les autres colonnes sont facultatives. En revanche, une entreprise dont le type est
absent ou `unknown` est exclue par prudence. Les valeurs de statut et de région
ci-dessus appartiennent au format synthétique, pas à une table de correspondance
officielle.

## Import, lots et reprise

Exemple sans écriture métier:

```powershell
python manage.py import_bce_csv .\fixtures\bce-synthetic.csv `
  --source-id fixture-2026-01 `
  --source-date 2026-01-15 `
  --batch-size 100 `
  --limit 500 `
  --dry-run
```

Le chemin peut viser un CSV ou un dossier; pour un dossier, seuls les CSV de premier
niveau sont traités, par ordre de nom. Les encodages `utf-8-sig`, `utf-8` et `cp1252`
sont acceptés; le défaut est `utf-8-sig`. `--source-date` accepte une date ISO; à
défaut, la date UTC de modification du fichier est utilisée.

La lecture est en flux et les écritures sont transactionnelles par lot. Chaque
exécution produit un `AgentRun`. Le mode dry-run n'écrit ni entreprise, unité,
`DataSource` ni `SourceRecord`. En mode persistant, les `SourceRecord` conservent
l'identifiant et la date du fichier, son empreinte SHA-256 et les numéros de lignes
concernés. Une réimportation est idempotente via les numéros BCE et identifiants
d'unité; les absences dans un fichier partiel ne suppriment aucune donnée.

En cas d'arrêt, relancer avec `--resume` et les mêmes options reprend l'exécution
interrompue uniquement si le contenu (SHA-256) et les paramètres correspondent. Le
fichier est relu pour reconstruire les statistiques; les lots déjà confirmés sont
ignorés pour l'écriture. Les erreurs CSV structurelles arrêtent l'import; les
enregistrements incohérents sont comptés et rejetés. Une correction qui modifie le
fichier nécessite une nouvelle exécution sans `--resume`.

## Conformité et correspondances à confirmer

Le format n'accepte aucune colonne de téléphone, d'email ou de contact personnel.
L'import ne constitue pas une preuve de droit de réutilisation: licence, conditions
d'accès, version NACE, colonnes et règles de région d'un export BCE réel doivent être
confirmées avant tout branchement à des données réelles ou usage en marketing direct.
Les régions d'un export réel ne seront pas déduites des codes postaux tant qu'une
correspondance officielle documentée ne sera pas validée.

## Source BCE officielle

La source en masse à utiliser est [BCE Open Data du SPF Economie](https://economie.fgov.be/fr/themes/entreprises/banque-carrefour-des/services-pour-tous/reutilisation-de-donnees/banque-carrefour-des-0),
et non le Public Search. Le SPF indique que les fichiers complets et les fichiers
de modifications sont publiés quotidiennement et restent accessibles 31 jours.
L'accès nécessite une inscription au [portail Open Data](https://kbopub.economie.fgov.be/kbo-open-data/login?lang=fr)
et l'acceptation préalable des [conditions de licence](https://economie.fgov.be/sites/default/files/Files/Entreprises/BCE/Licence-BCE-Open-Data-Conditions-d-utilisation.pdf).
L'accès SFTP doit être demandé au SPF à l'adresse indiquée sur sa page Open Data.

Le [Cookbook officiel](https://economie.fgov.be/sites/default/files/Files/Entreprises/BCE/Cookbook-BCE-Open-Data.pdf)
et le [catalogue des données réutilisables](https://economie.fgov.be/sites/default/files/Files/Entreprises/BCE/Catalogue-des-donnees-reutilisables-BCE-opendata.pdf)
décrivent les fichiers et champs officiels; le Cookbook documente notamment
`enterprise.csv` et `establishment.csv`. La licence, clause 2.2, interdit l'usage
des données à caractère personnel pour le marketing direct et traite notamment
toutes les données relatives aux entités enregistrées personnes physiques comme
des données à caractère personnel. La clause 2.8 exige d'indiquer la source et la
date de mise à jour. Le Public Search, lui, interdit la réutilisation de ses données
et le téléchargement systématique ou ininterrompu; ne l'utilisez pas pour constituer
la liste du pilote.

Une importation persistante de l'archive officielle exige une confirmation
distincte de l'acceptation de cette licence via
`BCE_OPEN_DATA_REUSE_APPROVED=true` et
`BCE_OPEN_DATA_REUSE_APPROVAL_REFERENCE=<référence>`. Ces paramètres ne sont pas
activés par défaut et ne peuvent pas être remplacés par l'approbation de la
politique interne de rétention. Les données de personnes physiques restent exclues.

L'adaptateur `kbo-open-data-1.0.0` lit un ZIP complet de version `1.0.0` et exige
une liste explicite de 1 à 10 numéros BCE. Il valide les colonnes utilisées dans
`meta.csv`, `enterprise.csv`, `denomination.csv`, `address.csv`, `activity.csv` et
`contact.csv`. Les champs mappés sont les numéros BCE, le statut, le type d'entité,
la dénomination de type `001`, l'adresse `REGO`, les activités `MAIN` de la version
NACE numérique la plus récente, et les contacts `EntityContact=ENT` /
`ContactType=WEB`. Les adresses de personnes physiques et les lignes contact
autres que `WEB` ne sont pas conservées. Le fichier `establishment.csv` n'est pas
encore importé.

Le format officiel ne fournit pas directement une région dans les colonnes lues.
Sans correspondance régionale externe vérifiée, la région reste `unknown` et
l'entreprise est écartée du ciblage Wallonie/Bruxelles. `--region-map` accepte un
objet JSON séparé, dont les clés sont des codes postaux belges à quatre chiffres et
les valeurs des régions de `DiscoveryRegion`; cette correspondance doit provenir
d'une source officielle documentée et n'est pas déduite par l'importeur.

Exemple de validation sans écriture métier:

```powershell
python manage.py import_bce_csv .\KboOpenData_full.zip `
  --format kbo-open-data-1.0.0 `
  --enterprise-number 0400522797 `
  --region-map .\statbel-postal-regions.json `
  --limit 1 `
  --dry-run
```

Le `SnapshotDate`, le numéro d'extraction, la version et le SHA-256 du ZIP sont
conservés comme provenance. Les mises à jour incrémentales ne sont pas acceptées :
leur sémantique doit être documentée séparément avant implémentation. Une importation persistante exige toujours une politique BCE approuvée, la
confirmation distincte de l'acceptation de la licence et respecte le plafond de
24 mois de HIVELAB-WEB-ACCESS-POLICY-001. Aucune durée contractuelle maximale de
conservation n'est déduite de ce plafond interne.

## Pilote BCE vers les pages originales

`run_bce_pilot` relie au pipeline de découverte une sélection explicite de
personnes morales actives et leurs contacts WEB BCE. Il accepte de 1 à 10
numéros BCE; chaque entreprise doit avoir une URL WEB unique et une région
Wallonie/Bruxelles déterminée par une table régionale documentée. Les domaines
et leurs conditions restent soumis au préflight; l'URL déclarée par la BCE ne
prouve ni la propriété du domaine ni les droits d'accès.

Copier d'abord l'archive dans le conteneur API, puis examiner le parcours
simulé et le préflight affiché:

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml cp .\KboOpenData_full.zip api:/tmp/KboOpenData_full.zip
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py run_bce_pilot --archive /tmp/KboOpenData_full.zip --enterprise-number 0400522797 --dry-run
```

Le dry-run simule les pages originales, exécute le pipeline de bout en bout et
annule toutes les écritures à la fin. Il n'effectue aucun appel HTTP réel. Il
nécessite tout de même les garde-fous et la configuration de réutilisation BCE
pour importer temporairement les seules entreprises sélectionnées dans sa
transaction.

Ne lancer l'exécution réelle qu'après avoir examiné les domaines, confirmé les
conditions externes de chaque site et vérifié que tous les contrôles du préflight
sont satisfaits:

```powershell
docker compose -p hivelab-sales-agent --env-file .env -f infrastructure\docker-compose.yml exec api python manage.py run_bce_pilot --archive /tmp/KboOpenData_full.zip --enterprise-number 0400522797 --execute --authorize-http
```

`--execute` sans `--authorize-http` est refusé. Un préflight bloqué annule
l'import sélectionné et arrête le traitement avant tout accès aux sites. Le
pilote utilise BCE comme fournisseur local d'URL, pas Brave; il désactive la
pagination et le crawl récursif, et plafonne les tentatives de recherche à 6,
les entreprises à 10, les pages métier à 30, les requêtes HTTP totales à 30 et
les candidats à 15. Il ne lance ni email, ni outreach, ni LLM. Pour les sièges
wallons, fournir en plus un `--region-map` issu d'une correspondance officielle
documentée.
