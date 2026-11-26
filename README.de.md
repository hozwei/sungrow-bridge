<!--
  - SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
  - SPDX-License-Identifier: MIT
-->
# sungrow-bridge

> Deutsche Fassung. English version: [README.md](README.md).

Eine lokale Anbindung eines **Sungrow-Hybridwechselrichters der Reihe SH-RT** an **Home Assistant**, die nur liest.
Sie liest den Wechselrichter über Modbus TCP im eigenen Netz, prüft jeden Wert, rechnet abgeleitete Werte dazu und
stellt alles als JSON über HTTP bereit. Home Assistant holt die Werte mit seiner eingebauten REST-Integration. Keine
Cloud, kein Konto, kein MQTT-Broker und nie ein Schreibzugriff auf den Wechselrichter.

Ein unabhängiges Projekt, weder von Sungrow noch von Home Assistant (siehe
[Zugehörigkeit und Marken](#zugehörigkeit-und-marken)).

## Wozu

- **Keine Cloud dazwischen.** Anbindungen über die Cloud des Herstellers bleiben stehen oder frieren ein, wenn die
  Cloud ablehnt oder etwas ändert. Die Anbindung spricht direkt mit dem Wechselrichter im LAN.
- **Energiezähler, denen man trauen kann.** Ein einzelner Lesefehler oder ein Neustart lässt einen Zähler kurz auf 0
  fallen und wieder zurückspringen. Die Langzeitstatistik von Home Assistant hält das für ein Zurücksetzen, und das
  Energie-Dashboard zeigt für den Tag Unsinn. Die Anbindung prüft jeden Zähler, bevor Home Assistant ihn sieht:
  Gesamtzähler laufen nie rückwärts, kein Zähler steigt schneller, als die Anlage liefern kann, und Tageszähler gehen
  nur um Mitternacht auf 0.
- **Friert nie ein.** Ein Wert, der nicht frisch ist, steht als `null` da; die Entität ist dann *nicht verfügbar*,
  statt einen alten Wert zu zeigen, mit dem Automationen weiterrechnen.
- **Nur lesen, von Grund auf.** Der Modbus-Client kann nur Leseanfragen schicken (Funktionen 3 und 4). Es gibt keinen
  Code zum Schreiben, und alles andere lehnt er ab.

## Was sie kann

- Rund 100 Entitäten: PV (auch je MPPT), Batterie (Ladestand, Leistung mit Vorzeichen, geladene und entladene
  Energie), Netz (Bezug und Einspeisung getrennt, je Phase), Hausverbrauch aus der Energiebilanz, Eigenverbrauch und
  Autarkie, der Energiefluss nach Wegen (PV → Haus, Batterie → Netz, …), Mittelwerte über 1 und 5 Minuten, Zustand und
  AC-Werte des Wechselrichters, Notstromausgang und die Einstellungen der Batterie (nur anzeigen). Vollständige Liste:
  [docs/entities.md](docs/entities.md).
- Schnelle Werte alle 10 s, langsame (Spannungen, Temperaturen, Einstellungen) alle 60 s, Gerätedaten stündlich.
- Die Konfiguration für Home Assistant liefert die Anbindung fertig, mit englischen oder deutschen Namen.
- Container-Image für linux/amd64, linux/arm64 und linux/arm/v7; läuft ohne root auf einem schreibgeschützten
  Dateisystem; wird jede Woche auf dem aktuellen offiziellen Python-Image neu gebaut.
- Nur Python-Standardbibliothek; läuft auch ohne Docker.

## Welche Wechselrichter

Getestet mit einem **SH10RT-V112**; sein LAN-Anschluss und sein WiNet-S-Modul antworten gleich. Das Registerverzeichnis
ist das der Reihe SH-RT (SH5.0RT, SH6.0RT, SH8.0RT, SH10RT und ihre Varianten -V112, -V122 und -20). Andere
Sungrow-Hybridwechselrichter mit denselben Registern können gehen, sind aber nicht getestet; wer einen ausprobiert,
schreibt bitte ein Issue mit der Ausgabe von `sungrow_bridge.py once`.

Die Anbindung braucht Modbus TCP auf Port 502 des LAN-Anschlusses oder des WiNet-S, sonst nichts. Sie öffnet je Takt
eine kurze Verbindung und schließt sie wieder; andere Modbus-Clients kommen also weiter dran.

## Schnellstart mit Docker Compose

1. [compose.yaml](compose.yaml) kopieren und `SUNGROW_HOST` auf die IP-Adresse des Wechselrichters (oder seines
   WiNet-S) setzen, `TZ` auf die eigene Zeitzone.
2. `docker compose up -d`
3. `curl http://<docker-host>:8080/api/v1/values` zeigt die Werte; `"ok": true` heißt, die schnellen Werte sind
   frisch. `docker logs sungrow-bridge` zeigt, was passiert ist (je eine Zeile bei Start, erstem Lesen, Fehler und
   Rückkehr).

Dasselbe mit `docker run`:

```sh
docker run -d --name sungrow-bridge --restart unless-stopped -p 8080:8080 \
  -e SUNGROW_HOST=192.0.2.50 -e TZ=Europe/Berlin -e BRIDGE_LANG=de -v sungrow-state:/state \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  ghcr.io/hozwei/sungrow-bridge:1
```

## Home Assistant

1. **Konfiguration holen.** `http://<docker-host>:8080/api/v1/homeassistant.yaml?lang=de` im Browser im LAN öffnen.
   Das ist ein fertiger Eintrag für die REST-Integration, Adresse und Seriennummer sind schon eingesetzt; ohne
   `?lang=de` kommen die englischen Namen (oder `BRIDGE_LANG=de` setzen). Ohne Browser:
   `docker exec sungrow-bridge python3 -I /app/sungrow_bridge.py ha-yaml --lang de --url http://<docker-host>:8080/api/v1/values`
2. **Unter `rest:` eintragen** in der `configuration.yaml`. Die Datei ist ein Eintrag der Liste unter `rest:`; sie
   gehört also unter ein vorhandenes `rest:`, oder man legt es an:

   ```yaml
   rest: !include sungrow_rest.yaml   # die geholte Datei, neben der configuration.yaml
   ```

3. **Laden.** Konfiguration prüfen, dann in den Entwicklerwerkzeugen (Reiter YAML) *REST-Entitäten* neu laden. Ist
   `rest:` neu in der Konfiguration, Home Assistant einmal neu starten.
4. **Energie-Dashboard.** Die Gesamtzähler nehmen, nicht die Tageszähler: Netzbezug *Sungrow Netzbezug gesamt*,
   Einspeisung *Sungrow Einspeisung gesamt*, Solarproduktion *Sungrow PV Ertrag gesamt*, Batterie *Sungrow Batterie
   geladen gesamt* und *Sungrow Batterie entladen gesamt*.

Gut zu wissen:

- Jede Entität hat eine `unique_id` (`sungrow_<seriennummer>_<schlüssel>`) und lässt sich in der Oberfläche
  umbenennen. Nach einem Update die Konfiguration neu holen; umbenannte Entitäten bleiben.
- Es gibt zwei Einspeisezähler: *Einspeisung gesamt* (`export_total_kwh`, am Zähler gemessen) und *PV eingespeist
  gesamt* (`pv_export_total_kwh`, die eigene Zählung des Wechselrichters für eingespeiste PV). Fürs Energie-Dashboard
  den ersten.
- Die Werte kommen alle 10 s statt alle paar Minuten wie bei Cloud-Anbindungen. Automationen, die auf jede Änderung
  auslösen, laufen öfter; für Regelungen gibt es die Mittelwerte über 1 und 5 Minuten.
- Werte, die sich ständig ändern (Phasen, MPPT, Flüsse, Mittelwerte), kann man vom Recorder ausnehmen, wenn man ihren
  Verlauf nicht braucht.
- `binary_sensor.sungrow_anbindung` (englisch `binary_sensor.sungrow_bridge_connected`) ist aus, wenn die schnellen
  Werte älter als 35 s sind: ein guter Auslöser für eine Benachrichtigung.

## Einstellungen

Alle Einstellungen kommen aus Umgebungsvariablen. Pflicht ist nur `SUNGROW_HOST`.

| Variable | Vorgabe | Bedeutung |
|---|---|---|
| `SUNGROW_HOST` | – | IP-Adresse oder Hostname des LAN-Anschlusses des Wechselrichters oder seines WiNet-S |
| `SUNGROW_PORT` | `502` | Port für Modbus TCP |
| `SUNGROW_UNIT` | `1` | Modbus-Unit |
| `SUNGROW_SERIAL` | leer | Seriennummer des Wechselrichters. Gesetzt: jede Verbindung prüft sie, ein anderes Gerät bekommt nach der Seriennummer keine Anfrage mehr. Leer: die Seriennummer der ersten Verbindung wird festgehalten (im Zählerstand) und ab dann geprüft |
| `SUNGROW_TIMEOUT_S` | `3` | Zeitgrenze je Anfrage, 1 bis 30 s |
| `BRIDGE_LISTEN` | `0.0.0.0:8080` | Adresse und Port des HTTP-Servers, `[::]:8080` für IPv6 |
| `BRIDGE_ALLOW` | private Netze | Kommagetrennte Adressen oder Netze, die lesen dürfen; Vorgabe `127.0.0.0/8`, `::1/128`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `fc00::/7`, `fe80::/10`. Loopback ist immer erlaubt (Healthcheck) |
| `BRIDGE_STATE_DIR` | `/state` | Ort des Zählerstands (`counters.json`); dort ein Volume einhängen |
| `BRIDGE_FAST_S` | `10` | Takt der schnellen Werte, 5 bis 60 s |
| `BRIDGE_SLOW_S` | `60` | Takt der langsamen Werte, 10 bis 600 s, nicht unter `BRIDGE_FAST_S` |
| `BRIDGE_STATIC_S` | `3600` | Takt der Gerätedaten, 600 bis 86400 s |
| `BRIDGE_LANG` | `en` | Sprache der Namen in der Konfiguration für Home Assistant: `en` oder `de` |
| `TZ` | `UTC` | Zeitzone, z. B. `Europe/Berlin`; für Zeitstempel und die Abweichung der Uhr des Wechselrichters |

## HTTP-Schnittstelle

Nur `GET` und `HEAD`, nur für `BRIDGE_ALLOW` und Loopback; alle anderen bekommen 403. Einzelheiten und Beispiele:
[docs/api.md](docs/api.md).

| Pfad | Inhalt |
|---|---|
| `/api/v1/values` | `ok` (schnelle Werte frisch), `updated`, `age_s`, `bridge`, `device` (Seriennummer, Modell, Firmware, Leistungen), `data` (alle Werte; `null` = nicht frisch oder an diesem Modell nicht vorhanden) |
| `/api/v1/status` | Zustand der Anbindung: Takte, Fehler in Folge, letzter Fehler, nicht lesbare Register, abgelehnte Werte mit Grund, Zählerstand |
| `/api/v1/catalog` | alle Entitäten mit entity_id, unique_id, Einheit, Klassen, Takt und Bedeutung (`?lang=de`) |
| `/api/v1/homeassistant.yaml` | die REST-Konfiguration für Home Assistant (`?lang=de`, `?url=…`) |
| `/healthz` | `200 ok`, solange die schnellen Werte frisch sind, sonst `503 stale` |

Version 1 der Schnittstelle ist stabil: Pfade, Aufbau von `values`, die Schlüssel in `data` und die unique_ids ändern
sich innerhalb der Hauptversion 1 nicht.

## Wie die Werte geprüft werden

| Prüfung | Regel | Folge |
|---|---|---|
| Seriennummer | erste Anfrage jeder Verbindung | anderes Gerät: keine Werte, Fehler im Protokoll und in `/api/v1/status` |
| Bereich | großzügige Grenzen je Wert, z. B. Ladestand 0–100 %, Frequenz 40–70 Hz | außerhalb: `null`, Eintrag unter `rejected` |
| Gesamtzähler | nie rückwärts; ein niedrigerer Stand gilt erst, wenn er 30 min ansteht und dabei nicht fällt (Zähler getauscht); beginnt nie bei 0 | Ausreißer: der letzte gute Stand bleibt |
| Tageszähler | niedriger nur am neuen Tag oder zwischen 23:30 und 00:30 (Uhr des Wechselrichters) auf höchstens die Hälfte oder 0,5 kWh, und erst bei der zweiten Lesung in Folge | eine einzelne 0 fällt heraus |
| Anstieg | höchstens 60 kW mal die Zeit seit dem letzten angenommenen Stand, plus 0,3 kWh | ein Sprung nach oben fällt heraus |
| Ladestand, Gesundheit | ein Sprung über 3 Punkte plus 3 je Minute (Gesundheit: 1 Punkt) gilt erst bei der dritten Lesung in Folge | ein einzelner Ausreißer fällt heraus |
| Ausfall mitten im Lesen | drei Anfragen in Folge ohne Antwort | der Takt endet, statt auf jedes Register zu warten |

Die zuletzt angenommenen Zählerstände speichert die Anbindung höchstens einmal je Minute und beim Beenden; so fällt
auch ein Ausreißer direkt nach einem Neustart auf. Die abgeleiteten Werte: Bezug und Einspeisung aus dem Zähler;
Batterieleistung mit der Richtung aus dem Energiefluss; Hausverbrauch = PV + Bezug + Entladen − Einspeisung − Laden
(ohne Wandlungsverluste); die Flüsse teilen PV zuerst dem Haus zu, dann der Batterie, dann dem Netz.

## Sicherheit

- Die Anbindung schreibt nie an den Wechselrichter, und der HTTP-Server beantwortet nur `GET` und `HEAD`.
- Eine Anmeldung gibt es nicht: Sie ist fürs LAN gedacht. `BRIDGE_ALLOW` so eng setzen wie gewünscht und den Port
  nicht ins Internet weiterleiten. Die Antworten enthalten Messwerte, Modell, Seriennummer und die Adresse des
  Wechselrichters, keine Geheimnisse.
- Das Image läuft als Benutzer 10001; das Beispiel startet es mit schreibgeschütztem Dateisystem, ohne
  Linux-Capabilities und mit `no-new-privileges`.
- Schwachstellen bitte vertraulich melden, siehe [SECURITY.md](SECURITY.md).

## Ohne Docker

Python 3.11 oder neuer, sonst nichts. `sungrow_bridge.py` und `sungrow_modbus.py` in einen Ordner laden, dann:

```sh
SUNGROW_HOST=192.0.2.50 TZ=Europe/Berlin BRIDGE_STATE_DIR="$HOME/.local/state/sungrow-bridge" \
  python3 sungrow_bridge.py serve
```

Oder den Befehl mit pipx installieren: `pipx install git+https://github.com/hozwei/sungrow-bridge@v1.1.0`, dann
`sungrow-bridge serve`. Weitere Befehle: `once` (einmal lesen, alles ausgeben), `ha-yaml`, `catalog`, `healthcheck`,
`version`; `--help` erklärt sie.

## Image-Tags und Updates

| Tag | zeigt auf |
|---|---|
| `1` | das neueste Release 1.x (empfohlen) |
| `1.1`, `1.1.0` | den neuesten Bau dieser Version |
| `latest` | das neueste Release |
| `1.1.0-<jjjjmmtt>` | genau einen Bau, wandert nie (zum Zurückgehen) |

Jeden Montag prüft ein Workflow, ob sich das offizielle Basis-Image `python:3.15-slim` geändert hat. Wenn ja, baut er
das neueste Release neu, lässt alle Tests auf allen drei Plattformen laufen und veröffentlicht es unter denselben Tags
und einem neuen datierten Tag. Eine neue Python-Linie übernimmt er nicht von selbst; die kommt mit einem Release.

Jedes Image trägt eine SBOM und die Herkunft des Baus sowie eine Attestation von GitHub, die man prüfen kann:
`gh attestation verify oci://ghcr.io/hozwei/sungrow-bridge:1 --owner hozwei`

## Entwicklung

```sh
python3 -I -B -m unittest discover -s tests -v      # PyYAML ist optional (Tests der YAML)
bash tests/image_smoke_test.sh <image>              # braucht Docker
python3 sungrow_bridge.py catalog --format md > docs/entities.md   # nach Änderungen an den Entitäten
```

Die Tests nutzen einen nachgebauten Wechselrichter (`tests/fake_inverter.py`, erfundene Werte) und erreichen nie ein
echtes Gerät. Issues und Pull Requests sind willkommen. Das Repo wird aus einer eigenen Arbeitskopie gepflegt; ein Pull
Request wird deshalb von Hand übernommen und geschlossen, sobald `main` die Änderung enthält.

## Zugehörigkeit und Marken

Dieses Projekt gehört weder zu Sungrow Power Supply Co., Ltd. noch zur Open Home Foundation und wird von ihnen weder
unterstützt noch gefördert. *Sungrow*, *iSolarCloud*, *WiNet* und *Home Assistant* sind Marken ihrer Inhaber und
stehen hier nur, um zu sagen, womit das Projekt zusammenarbeitet.

Die Registeradressen folgen Sungrows Modbus-Protokoll für Hybridwechselrichter und der Registerliste der Community
[mkaiser/Sungrow-SHx-Inverter-Modbus-Home-Assistant](https://github.com/mkaiser/Sungrow-SHx-Inverter-Modbus-Home-Assistant).

## Lizenz

[MIT](LICENSE)
