# ECUTech by MSMotorsport06

> ⚑ **Usage exclusivement sur piste / circuit fermé, véhicule de compétition.** Les fichiers
> produits ne sont pas homologués pour la circulation sur route ouverte.

Logiciel de reprogrammation moteur : analyse de fichiers ECU, **détection automatique des
cartographies**, **création de mappacks**, et **solutions automatiques** (Stage 1, Stage 2,
hardcut / launch, pops & bangs, flammes, deep idle, Vmax, régime maxi), avec un **assistant IA**
(Claude) pour identifier les cartes et générer des plans de modification.

> Version 0.1 : produit fonctionnel. L'interface et le design seront affinés ensuite.

## Installation

### Windows (application prête à l'emploi)

Téléchargez la dernière version dans **[Releases](../../releases)** :

* **`ECUTech-Setup.exe`** — installeur classique (menu Démarrer + raccourci bureau) ;
* **`ECUTech.exe`** — version portable (aucune installation : double-cliquez).

Au lancement, une petite fenêtre s'ouvre et l'interface apparaît dans votre
navigateur (`http://127.0.0.1:…`). Fermez la fenêtre pour quitter. Rien d'autre
à installer (Python inclus dans l'exécutable).

> Les binaires Windows sont compilés automatiquement par GitHub Actions
> (runner Windows, PyInstaller + Inno Setup) — voir
> `.github/workflows/windows-build.yml`. Pour compiler soi-même :
> `packaging\build_windows.bat`.

### Python (toutes plateformes, développement)

```bash
pip install -e ".[ai]"        # Python 3.10+
ecutech serve                 # interface : http://127.0.0.1:8600
```

## Utilisation rapide

| Commande | Rôle |
|---|---|
| `ecutech info fichier.bin` | Identification (constructeur, famille, n° logiciel/matériel, carburant) |
| `ecutech scan fichier.bin --out pack.ecumap --csv cartes.csv` | Détection + mappack |
| `ecutech scan fichier.bin --all` | Détection **exhaustive** (toutes les tables) |
| `ecutech solutions` | Liste des solutions et de leurs paramètres |
| `ecutech apply fichier.bin stage1 pops_bangs -p boost_max=2400 --out tune.bin` | Application (plusieurs solutions possibles) |
| `ecutech apply fichier.bin stage1 --dry-run` | Aperçu sans écrire |
| `ecutech apply fichier.bin stage2 flames --max` | Pousser au maximum (profil piste) |
| `ecutech ai fichier.bin "stage 1" --classify --apply` | Plan automatique par IA |
| `ecutech diff ori.bin mod.bin --mappack pack.ecumap` | Comparaison carte par carte |
| `ecutech banks fichier.bin` | Détecter les map switch / bancs alternatifs |
| `ecutech multimap fichier.bin eco_sport_track --out dossier` | Générer plusieurs cartographies |
| `ecutech multimap fichier.bin --switched` | Un seul fichier commutable (ECU compatible) |
| `ecutech checksum fichier.bin` | Détection des checksums globaux |
| `ecutech demo demo.bin --fuel diesel` | Fichier ECU de démonstration |

Interface web : ouverture de fichier, liste des cartes avec niveau de confiance, éditeur de
table (heatmap, sélection à la souris, +%, +valeur, =valeur, double-clic pour éditer une cellule),
vue différence / % vs origine, courbes, définition de carte éditable, solutions avec aperçu
avant application, assistant IA, annuler/rétablir, export .bin / mappack / CSV, vue hexa.

## Fonctionnement

### 1. Détection des cartographies (`ecutech/core/finder.py`)
- **Cartes à en-tête** `[nx][ny][axe X][axe Y][données]` (format Bosch Kennfeld / Kennlinie), en
  8 et 16 bits, données signées ou non, stockage ligne ou colonne, little/big endian.
- **Scan profond** des tables sans en-tête : repérage des zones « lisses », découpage optimal
  (colonnes/lignes) par rugosité de 2e ordre, puis recherche des axes croissants juste avant.
- **Mode exhaustif** (`--all` en CLI, case « détection exhaustive » dans l'interface,
  `thorough=True`) : axes jusqu'à 96, scan aveugle 8 **et** 16 bits, segments plus courts,
  seuil de confiance abaissé (0.3) et conservation de **toutes** les tables, y compris non
  identifiées. Plus lent, davantage de candidats incertains à trier ensuite (confiance / IA).
  Le mode exhaustif ne perd jamais une carte trouvée en mode normal.
- Score de confiance par carte ; dédoublonnage des chevauchements.

### 2. Identification (`ecutech/core/classifier.py`)
Interprétation des axes (régime, charge, pédale, pression, température, IQ, vitesse) en
testant les facteurs usuels des grandes familles d'ECU, puis test d'hypothèses par catégorie
(allumage, allumage en décélération, turbo, lambda, volonté conducteur, limiteur de fumée,
limiteurs de couple / régime / vitesse, ralenti, coupure d'injection en décélération…).

### 2 bis. Identification complète et map switch
- **Toutes les cartes sont caractérisées** : au-delà des catégories moteur (allumage, turbo,
  lambda, VVT, wastegate, cliquetis, injection, rail, limiteurs…), toute carte restante reçoit
  un nom descriptif d'après ses axes (ex. « Table Charge×Régime »), un type « axe/échelle » si
  c'est une échelle, ou « sélecteur de cartographie » si c'est une petite table d'index.
  Aucune carte ne reste anonyme.
- **Map switch** (`ecutech/core/banks.py`) : détection des bancs de calibration alternatifs —
  cartes de structure identique partageant les mêmes axes, ou copies quasi identiques à
  d'autres adresses — et des sélecteurs. Base d'un fonctionnement multimap.

### 3 bis. Multimap (`ecutech/core/multimap.py`)
Plusieurs calibrations dans un projet :
1. **Fichiers séparés** (toujours possible) : une variante par niveau (Origine / Stage 1 /
   Stage 2 piste, ou Éco / Sport / Piste), chacune un `.bin` complet prêt à flasher.
2. **Commutation interne** (ECU compatible) : si le mappack déclare un bloc `multimap`
   (`selector` + `banks`), chaque variante est écrite dans son banc et le sélecteur réglé →
   **un seul fichier** avec cartographies commutables. Sans ce profil, la commutation dépend du
   logiciel de l'ECU : les variantes sont fournies en fichiers séparés.

Préréglages fournis : `road_track` (Origine/Stage 1/Stage 2 piste), `eco_sport_track`,
`ms43` (BMW M54/M56 Siemens MS43 : Map 1 Origine / Map 2 Sport / Map 3 Piste).
Option « Pousser au maximum » applicable aux variantes.

### 3 ter. BMW Siemens MS42 / MS43 et définitions XDF
Les calculateurs **Siemens/Continental MS42 (M52TU), MS43 (M54/M56) et MSS5x (S54)**
sont identifiés (signatures + heuristique BMW 512/256 Ko). Les firmwares custom MS43
exposent 3 bancs de calibration commutables ; le préréglage multimap `ms43` et le
catalogue `MS43_OPTIONS` (Stage 1, pédale sport, suppression limiteur de vitesse,
rupteur, launch/flat-shift, pops & bangs, ralenti, VANOS) regroupent les options
connues — **hors suppressions d'émissions, non fournies, y compris pour la piste**.

Les **adresses exactes** proviennent d'une définition **TunerPro XDF** vérifiée que vous
importez — ECUTech **n'invente aucune adresse** (une adresse erronée peut détruire moteur
ou calculateur). Le parseur XDF (`ecutech/formats/xdf.py`) lit les tables, axes et équations
`MATH`, et les convertit en cartographies ECUTech :

| Commande / action | Effet |
|---|---|
| `ecutech xdf def.xdf --out def.ecumap` | Convertir un XDF en mappack |
| `ecutech scan fichier.bin --xdf def.xdf` | Appliquer les adresses exactes du XDF |
| Interface → *Export / Mappack* → **Importer une définition XDF** | Même import côté navigateur |

#### Profils constructeur embarqués

ECUTech est livré avec des définitions **vérifiées** prêtes à l'emploi
(`ecutech/profiles/`), importées des définitions communautaires du MS4X Wiki —
**aucune adresse n'est inventée** :

* `ms43-stock` : définitions d'origine BMW Siemens MS43 au format **RomRaider**,
  pour toutes les versions d'usine (430037…430069, Extended Load). Le firmware
  exact est **reconnu automatiquement** dans le `.bin` par sa signature
  (`internalidstring`), donc seules les bonnes adresses sont appliquées.
* `ms43x` : firmware custom piste **MS43X001** (XDF, 3772 paramètres) — boost
  boucle fermée, overboost, flex fuel, launch control, no-lift-shift, rolling
  anti-lag, limiteur à coupure d'allumage.

Le parseur RomRaider (`ecutech/formats/romraider.py`) gère la hiérarchie
base/enfant, les échelles (`expression`), les axes adressés ou statiques et la
détection de firmware par signature.

| Commande / action | Effet |
|---|---|
| `ecutech profiles` | Lister les profils et versions de firmware embarqués |
| `ecutech profiles fichier.bin` | Profils pertinents + firmware détecté pour ce binaire |
| `ecutech scan fichier.bin` | Applique automatiquement le profil si la signature est trouvée |
| `ecutech scan fichier.bin --profile ms43-stock:430069` | Forcer un profil / une version |
| Interface → *Export / Mappack* → **Profils constructeur** | Détection + application en un clic |

### 2 quater. Bosch EDC / ME / MED et import A2L (`ecutech/formats/a2l.py`)

Les calculateurs **Bosch** sont les plus répandus (VAG, BMW, Mercedes, PSA…).
ECUTech **identifie** les familles (signatures) : essence **ME7, MED7, ME9,
MED9, ME17, MED17, MEVD17, MG1**, diesel **EDC15, EDC16, EDC17, MEDC17, MD1,
MDG1**, plus numéros Bosch (`0 261…`/`0 281…`) et références VAG.

Comme ces familles comptent des **milliers** de variantes, on ne peut pas toutes
les embarquer. La réponse scalable est l'**importeur A2L (ASAP2 / ASAM MCD-2 MC)**,
le format de calibration **natif Bosch/ETAS** livré avec presque tous ces
calculateurs : il donne **les adresses et conversions exactes** de *n'importe quel*
EDC/ME/MED. ECUTech n'invente aucune adresse.

Le parseur A2L lit `CHARACTERISTIC` (VALUE/CURVE/MAP/VAL_BLK), `AXIS_PTS`,
`RECORD_LAYOUT` (types de données, boutisme) et `COMPU_METHOD`
(IDENTICAL / LINEAR / RAT_FUNC, avec **inversion correcte** int→physique), plus
un **lexique Bosch** nommant les cartes célèbres (KFZW, KFMIRL, LDRXN, LAMFA,
KFKHFM, NMAX…). Les adresses A2L étant des adresses mémoire, `--addr-offset`
les ramène à la position dans le `.bin` (auto 0x80000000 pour TriCore), et un
contrôle avertit si une carte tombe hors du fichier.

| Commande / action | Effet |
|---|---|
| `ecutech a2l def.a2l --out def.ecumap` | Convertir un A2L en mappack |
| `ecutech scan fichier.bin --a2l def.a2l [--addr-offset 0x80000000]` | Appliquer les adresses exactes |
| Interface → *Export / Mappack* → **Importer un A2L (Bosch)** | Même import côté navigateur |

#### Bibliothèque A2L (« tous vos A2L » utilisables d'un coup)

ECUTech **n'embarque aucun A2L** : les A2L d'usine sont la propriété de Bosch /
des constructeurs et ne peuvent pas être redistribués dans un produit (et « tous »
représenterait des centaines de Go). À la place, une **bibliothèque personnelle**
(`ecutech/core/a2l_library.py`) rend **l'ensemble de vos A2L utilisables d'un seul
coup** : déposez-les une fois (dossier ou `.zip`), ECUTech les **indexe** (cache
par taille/mtime) et, à l'ouverture d'un binaire, **associe automatiquement** le
bon A2L grâce à l'**EPK** (identifiant EPROM) présent dans le `.bin`. L'application
auto n'a lieu que si l'EPK est trouvé *et* que les adresses tombent dans le fichier.

Dossiers : `~/.ecutech/a2l/` (personnel) et `ecutech/profiles/a2l/` (A2L libres
de droits éventuels). 

| Commande / action | Effet |
|---|---|
| `ecutech a2l-lib --add <dossier\|fichier.a2l\|archive.zip>` | Ajouter des A2L à la bibliothèque |
| `ecutech a2l-lib` | Lister les A2L indexés |
| `ecutech a2l-lib fichier.bin` | A2L dont l'EPK est présent dans ce binaire |
| `ecutech scan fichier.bin` | Associe et applique automatiquement l'A2L reconnu |
| Interface → *Export / Mappack* → **Bibliothèque A2L** | Ajout (.a2l/.zip), détection et application |

### 3. Mappacks (`ecutech/core/mappack.py`, `library.py`)
Format `.ecumap` (JSON) : définitions complètes + checksums + signatures binaires permettant
de **relocaliser** le mappack sur une autre version de logiciel. Les mappacks placés dans
`ecutech/library/` ou `~/.ecutech/library/` sont appliqués automatiquement quand un fichier
correspond (même n° logiciel) : c'est la base de données de profils du produit.

### 4. Solutions (`ecutech/solutions/`)
Chaque solution calcule un plan (aperçu), puis l'applique. Les modifications sont progressives
(rampes sur les axes) et passent par des garde-fous.

| Solution | Contenu |
|---|---|
| `stage1`, `stage2`, `stage3` | Couple, volonté conducteur, injection/fumée, rail, turbo (consigne + limite), avance, lambda pleine charge, Vmax |
| `torque_off` | Limiteurs de couple relevés au plafond du profil |
| `overboost` | Surpression dans une fenêtre de régime |
| `e85` | Bioéthanol : injection +30 %, avance relevée |
| `rail` | Pression rail diesel |
| `pedal_sport` / `eco` | Réponse pédale sport / adoucie |
| `hardcut` | Launch control, coupure franche, flat shift, régime maxi |
| `pops_bangs`, `flames`, `antilag` | Crépitements, flammes, anti-lag rallye (intensité jusqu'à « extrême », option moteur froid) |
| `deep_idle` / `idle_up` | Ralenti grave / ralenti piste relevé |
| `vmax_off`, `rev_limit` | Vitesse maxi (jusqu'à 400 km/h), régime maxi (jusqu'à 9500 tr/min) |

**Case « Pousser au maximum (piste) »** (interface, `--max` en CLI, `-p max_mode=1`) :
remplit chaque solution avec son préréglage maxi et passe au profil de sécurité **piste**
(`SAFETY_TRACK` : avance +8°, turbo 4 bar abs., lambda 0.70, couple +150 %…). Le profil piste
garde des bornes physiques ; au-delà, l'édition manuelle des cartes reste libre.

Non fourni : suppression FAP/DPF, EGR, AdBlue/SCR, catalyseur, sondes O2 (dispositifs
d'invalidation antipollution, poursuivis comme tels en UE et aux US quelle que soit la mention
« piste »).

### 5. IA (`ecutech/ai/assistant.py`)
Claude reçoit un résumé compact des cartes (axes, statistiques, aperçu) et renvoie un JSON
structuré (sortie contrainte par schéma) : identification des cartes ou opérations de
modification. **L'IA n'écrit jamais directement dans le fichier** : ses opérations passent par
le même moteur et les mêmes garde-fous que les solutions, avec aperçu avant application.

Configuration : `ant auth login` (ou variable `ANTHROPIC_API_KEY`). Modèle :
`claude-opus-5-5` (modifiable via `ECUTECH_AI_MODEL`). Sans identifiants, tout le reste
fonctionne hors ligne.

### 6. Checksums (`ecutech/core/checksum.py`)
Algorithmes somme 8/16/32 bits, complément, CRC16, CRC32 par blocs, détection automatique des
checksums globaux, blocs définis dans les mappacks.

### 7. Licences (`ecutech/licensing.py`)
Licences signées Ed25519 (niveaux demo / standard / pro, expiration, liaison au poste).
```bash
ecutech license keygen                       # une seule fois, côté vendeur : garder vendor_keys/ SECRET
ecutech license issue --name "Garage X" --days 365 --tier pro [--machine ID_POSTE]
ecutech license activate ECUT-...            # côté client (ou clic sur le badge dans l'interface)
```
Tant que `keygen` n'a pas été lancé, le build est en mode développeur (tout débloqué).

## Limites actuelles (à connaître avant commercialisation)

- **Fiabilité selon l'ECU** : la détection heuristique est validée sur des fichiers de
  structure Bosch (en-têtes intégrés) ; sur Siemens/Continental, Delphi, Denso, Marelli les
  cartes sans en-tête sont trouvées par le scan profond mais l'identification sera moins sûre.
  La fiabilité commerciale viendra de la **bibliothèque de mappacks** validés par ECU / n°
  logiciel (créés avec l'outil puis vérifiés) et de l'assistant IA.
- **Checksums** : chaque famille a ses algorithmes propres ; il faut ajouter les profils
  checksum par famille. Les ECU signés (MG1, MD1, SIMOS18 récents…) nécessitent un outil
  d'écriture qui gère la signature. Sans profil, le logiciel le signale et le fichier doit être
  corrigé par l'outil de flash (KESS, KTAG, Autotuner, Flex…).
- **Lecture / écriture du calculateur** : ECUTech travaille sur les fichiers ; il ne pilote pas
  encore d'interface OBD/BDM.
- **Launch control / hardcut** : nécessitent souvent des cartes ou options propres à chaque
  logiciel ; sans elles, la solution l'indique clairement.
- Toujours valider sur banc / logs (pression turbo, AFR, cliquetis, EGT).

## Tests

```bash
pip install -e ".[dev,ai]"
pytest -q
```
Les tests génèrent des fichiers ECU synthétiques (essence/diesel, LE/BE) et vérifient la
détection, l'identification, chaque solution, les garde-fous, les mappacks et leur
relocalisation, les checksums, les licences et l'API web.

## Structure

```
ecutech/
  core/        binfile, maps, finder, classifier, checksum, mappack, library, project, synth
  solutions/   base (moteur, zones, garde-fous), catalog (Stage 1/2, hardcut, pops, flammes, deep idle…)
  ai/          assistant Claude (identification + plans)
  web/         API FastAPI + interface (static/)
  licensing.py, cli.py
tests/
```
