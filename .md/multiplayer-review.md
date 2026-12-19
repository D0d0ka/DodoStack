# ZIP-mängu ja DodoStacki multiplayer-toe ülevaatus

Uuritud fail: `service-source (1).zip`. Ülevaatus põhineb lähtekoodil ja
staatilisel auditil; ZIP-i rakendust hostis ei käivitatud. FPS-i, võrguviivitust
ega mängijate arvu piiri pole mõõdetud.

Mäng on jagatud 40 × 24 ruuduga 2D maailm, mida näidatakse Canvas2D raycasting'u
abil esimese isiku vaatena. See ei sisalda päris kolmemõõtmelist plokimaailma,
WebGL-renderdajat, vaba hiirega vaatamist ega pidevat liikumist.

## Miks mängutunne on hüplik

- `static/app.js`: `sendAction` blokeerib järgmise sisendi `busy` lipuga kuni
  HTTP-vastuse saabumiseni. Liikumine ja kaamera sõltuvad võrgu edasi-tagasi ajast.
  `requestAnimationFrame` puudub; pilti joonistatakse serverivastuse järel.
- Sama fail: klahvivajutus liigutab ühe ruudu ning pööramine toimub nelja
  ilmakaare vahel. Klahvi hoidmine sõltub brauseri klahvikordusest.
- Teiste mängijate olekut küsitakse 2000 ms järel. Interpoleerimist ja kohalikku
  liikumise ennustamist pole. Pollingu vastus võib uuema tegevusvastuse üle kirjutada.
- `app.py`: iga olekuvastus loeb ja saadab kõik 960 kaardiruutu, mängijad,
  vastased ja vestluse. Ka `GET /api/state` muudab maailma ning võib luua mängija.
  Liikumised kirjutatakse SQLite'i; maailmasammud teevad vastaste kaupa päringuid.
- Canvas joonistab iga kord ka kogu minikaardi. 960 px laiuse vaate 480 kiire
  korral võib üks renderdus teha ligikaudu veerand miljonit proovipunkti,
  kui kiired läbivad kogu vaateulatuse. See on koodist arvutatud ülempiiri
  suurusjärk, mitte jõudlusmõõtmine.
- Serveris puuduvad liikumise ajapõhine kiiruspiir ja mängijate kohaloleku aegumine.
  „Players online” sisaldab ka andmebaasi jäänud eemalolevaid mängijaid.
- Mängu neli ühiktesti kontrollivad abifunktsioone, mitte multiplayer'i,
  liikumiskiirust, marsruutide turvalisust ega brauseri jõudlust.

## Selles muudatuses lisatud tugi

`dodo.realtime.SimulationRoom` hoiab väikese toa ajutist olekut mälus ning
arvutab fikseeritud ajasamme serveri monotoonse kella järgi. Sisendite järjekorranumbrid,
rakendatud sisendi kinnitus, lukustus, aegumine ning mahu- ja järelejõudmispiirid
annavad väikese prototüübi jaoks ühise aluse. Andmebaasi ei kirjutata iga liikumist.
Sama olekut saab versiooni abil korduvast vastusest välja jätta.

See on päringutest käivitatav ühe protsessi abivahend, mitte WebSocket-server
ega pidevalt töötav mängumaailm. Teenus kontrollib endiselt kontot, CSRF-i,
toa liikmesust, kokkupõrkeid, kiirust ja muid mängureegleid.
Loe `dodo/realtime.md` ühendamise näidet ja piiranguid.

VibeYourDodoStacki agendi juhised nõuavad nüüd päris 3D soovi puhul WebGL-i,
võrgust sõltumatut animatsioonitsüklit, kohalikku ennustamist, teiste mängijate
interpoleerimist ja eraldi jõudluskontrolle. Audit hoiatab heuristiliselt
klaviatuuriga juhitava Canvas-mängu puhul, mille skriptides puudub animatsioonitsükkel.
ZIP-i staatiline audit tuvastas selle hoiatuse; manifesti/Pythoni/Jinja vigu ei leitud.

## Mängu järgmine arendusetapp

Sujuva Minecrafti-laadse mängu jaoks tuleb mängu klient ümber teha: kohalik
WebGL-renderdus, pidevad koordinaadid ja hiirega kaamera; maastiku laadimine tükkidena;
väikesed võrgusõnumid ning autoriteetne serveri simulatsioon. Salvestused ja ühekordsed
ehitamis-/inventaritoimingud jäävad eraldi püsikihti. Lihtsalt pollingu intervalli
vähendamine suurendaks olemasoleva lahenduse koormust ega parandaks selle ülesehitust.

Muudatused on hosti ja bundeldatud studio lähtekoodis. Olemasolev ZIP-mäng ei ole
ümber kirjutatud ega paigaldatud teenus automaatselt uuendatud. Studio juhiste/auditi
aktiveerimiseks uuenda paigaldatud VibeYourDodoStacki Service Store'i kaudu;
seisatud tööruumis saab kasutada `data.py services update vibeyourdodostack`.
