# Interface commerciale

L'export Odoo est accessible aux utilisateurs autorisés depuis une fiche entreprise ou la sélection de la liste. La sélection conserve les entreprises choisies entre les pages et les filtres ; le préflight accepte au maximum 100 entreprises. La liste affiche le statut d'export et, pour les transferts réussis, un lien Odoo lorsqu'il est disponible.

La prévisualisation est préparée en arrière-plan et peut prendre du temps : elle génère et conserve un brouillon et recherche les doublons, sans créer de lead. Vérifiez les blocages et les sources et hypothèses en lecture seule, puis relisez et modifiez le résumé et le brouillon d'e-mail. Les modifications locales ne sont transmises qu'à la confirmation de l'export. Les sources sont reconstruites depuis les preuves conservées lors de l'export. Les doublons possibles exigent une confirmation distincte. Lorsqu'un seul partenaire existant correspond exactement au numéro TVA et qu'il est actif, sa liaison au lead reste facultative et exige une autre confirmation : cette correspondance ne prouve pas l'identité. La création ne démarre qu'après la confirmation humaine explicite ; les éléments bloqués, déjà exportés ou incertains ne sont pas envoyés.

Le suivi du lot est conservé dans l'onglet du navigateur, y compris après rechargement. Une erreur de distribution sur un élément en attente permet de relancer explicitement la distribution du même élément. Les échecs peuvent être relancés individuellement, ou repréparés pour revoir le contenu et confirmer les doublons avant une nouvelle tentative dans leur lot d'origine, y compris depuis une nouvelle sélection. Pour un résultat incertain ou un envoi bloqué par l'interruption d'un travailleur, l'action ne fait qu'une réconciliation, sans nouvelle création. Si la réponse à la confirmation est perdue, vérifiez l'état dans Odoo avant toute nouvelle tentative.

```powershell
cd frontend
npm test
npm run build
```
