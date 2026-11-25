# Import CSV BCE (format de fixture synthétique)

## Limites du format

Le format accepté par `import_bce_csv` est un contrat **local et synthétique**,
`hivelab-bce-synthetic-v1`; il ne décrit pas le format officiel BCE. Aucun fichier
BCE officiel n'est fourni dans le workspace. Ne passez pas les fichiers Open Data
bruts à cette commande et ne présentez pas un import de fixture comme un import BCE.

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

## Source BCE officielle et import réel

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

L'adaptateur actuel ne sait pas encore lire les fichiers officiels ni préserver leur
provenance et leur licence : il écrit explicitement une provenance synthétique et
des droits non vérifiés. Avant tout import réel, il faut donc ajouter et tester un
mapping versionné du Cookbook vers le schéma interne, conserver la source, la date
de publication, l'empreinte du fichier et la référence d'acceptation de licence, et
exclure les entités enregistrées personnes physiques. Après ce mapping seulement,
le flux prévu est : télécharger le fichier complet via le portail autorisé, valider
un échantillon avec le Cookbook, convertir en `hivelab-bce-synthetic-v1`, lancer
`import_bce_csv --dry-run --limit 10`, vérifier les rejets et la provenance, puis
autoriser séparément l'import persistant. Les fichiers de modifications ne doivent
pas être appliqués avant confirmation de leur sémantique et de l'ordre de reprise.
