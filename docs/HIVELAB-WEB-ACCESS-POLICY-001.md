# HIVELAB-WEB-ACCESS-POLICY-001

## Statut et portée

Les durées internes ci-dessous ont été validées dans la demande S2-P08 reçue le
2026-11-25T23:47:42.873+01:00. Cette validation porte uniquement sur les plafonds
de conservation internes. Elle ne constitue ni une approbation vérifiée des
contrôles d'accès, ni une acceptation de licence BCE, ni une autorisation donnée
par les sites. La licence, les conditions d'accès et les restrictions de chaque
source priment toujours sur les durées définies ici.

L'identité de l'approbateur n'est pas enregistrée dans ce document. La validation
doit être reliée à un compte Django staff actif lors de l'approbation durable :
`SourceRetentionPolicy.approved_by` et `approved_at` sont alors renseignés par
l'application. Ne pas saisir une identité ou une date manuellement.

Le périmètre est limité à la prospection B2B de personnes morales belges, aux
données BCE dont la réutilisation est autorisée et aux pages publiques des
entreprises. Aucune collecte systématique de données personnelles n'est permise.
Sont interdits l'accès authentifié, le contournement technique, les CAPTCHA, les
mesures anti-robots contournées, l'outreach automatique et la création CRM
automatique.

## Admission des domaines

Un domaine `WEB` présent dans les données BCE est une piste, pas une preuve que le
domaine est officiel ni une autorisation de le consulter. L'admission peut être
automatique seulement après contrôle de la cohérence entreprise-domaine et des
conditions ci-dessous :

1. La déclaration BCE concerne la personne morale visée et n'est pas expirée.
2. Le domaine est normalisé et sa cohérence avec l'entreprise est établie; toute
   ambiguïté entraîne une exclusion et une revue humaine. L'admission automatique
   exige une déclaration WEB dans le snapshot officiel BCE, une entreprise active
   unique en Wallonie ou à Bruxelles et une référence de provenance non expirée.
3. La résolution DNS ne retourne que des adresses publiques. Les contrôles SSRF,
   DNS rebinding et métadonnées locales restent actifs.
4. HTTPS est requis. Les redirections sont limitées et restent sur le même site;
   chaque destination est revalidée.
5. `robots.txt` est respecté. Un refus, une réponse ambiguë ou une erreur
   empêchant de déterminer l'accès entraîne l'abandon.
6. Les conditions d'utilisation sont vérifiées lorsqu'elles sont accessibles.
   Une restriction ou une ambiguïté entraîne l'exclusion; une référence de
   politique interne ne remplace jamais l'autorisation externe.
7. Aucun espace authentifié, mécanisme de protection ou contenu personnel
   superflu n'est consulté.

Une politique documentée peut remplacer l'approbation manuelle systématique d'un
domaine, mais ne peut pas neutraliser ces contrôles ni déclarer un domaine BCE
automatiquement vérifié.

## Conservation maximale du pilote

Les durées sont des plafonds, non des obligations de conservation. Une durée plus
courte imposée par une source s'applique. Le point de départ est la dernière
consultation ou actualisation autorisée.

| Catégorie | Plafond |
| --- | ---: |
| Données BCE de personnes morales | 730 jours |
| HTML brut | 1 jour maximum |
| Faits commerciaux issus de pages originales | 365 jours |
| Signaux et hypothèses commerciales | 180 jours |
| Preuves (URL, date de consultation et référence de source) | 365 jours |
| Journaux techniques sans données personnelles | 30 jours |

Le pipeline ne persiste pas le HTML brut : les octets HTTP ne sont utilisés qu'en
mémoire pour l'extraction, puis abandonnés. Cette règle est plus stricte que le
plafond d'un jour. Les extraits factuels utilisés comme preuve expirent au plus
tard après 365 jours; les hypothèses et candidats de qualification expirent au
plus tard après 180 jours.

## Plafonds du pilote à deux entreprises (S2-P08)

- 2 personnes morales au maximum.
- 3 pages métier au maximum par entreprise.
- 10 requêtes HTTP au maximum pour le pilote, redirections et tentatives échouées
  comprises.
- Aucun crawl récursif; seules les pages explicitement sélectionnées sont
  consultées.
- Aucun Brave, LLM, email, outreach ou création automatique dans Odoo CRM.

Les quotas sont réservés de manière atomique avant chaque requête HTTP, y compris
robots.txt et chaque redirection. Une tentative incertaine consomme le quota. Le
plafond atteint arrête explicitement le traitement. Les compteurs de pilote sont
persistants et partagés entre les AgentRuns : un retry ne réinitialise pas les
quotas. Les consultations nécessaires à robots.txt ne peuvent pas déclencher un
crawl.

## Contrôle et arrêt

Avant le pilote, le préflight doit confirmer les politiques de rétention approuvées,
les sources BCE autorisées, les domaines candidats, les contrôles d'accès, les
plafonds et l'absence de tâches d'outreach. Un préflight bloqué interdit toute
consultation réelle. Une autorisation utilisateur explicite, donnée après
présentation des domaines et des limites, est requise pour le premier accès HTTP.

La commande `python manage.py apply_s2p06_retention_policy
--approver-username <utilisateur-staff>` enregistre et approuve les deux
politiques; elle n'est pas une commande de brouillon. Elle fixe la référence
interne et renseigne l'approbateur actif ainsi que l'heure de validation. Son
option `--dry-run` n'écrit pas les politiques, mais requiert également un compte
staff actif. L'approbation durable ne doit être effectuée qu'après vérification
des valeurs et de l'approbation interne; elle ne remplace jamais les autorisations
externes. Le préflight doit réussir avant toute consultation réelle.

En cas d'erreur, dépassement, restriction contractuelle, changement de
configuration, redirection inattendue, domaine ambigu ou rétention non approuvée,
le traitement s'arrête pour l'élément concerné et conserve uniquement les
métadonnées minimales nécessaires à l'audit autorisé.
