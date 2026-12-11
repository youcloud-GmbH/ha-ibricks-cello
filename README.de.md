# iBricks Cello V2 für Home Assistant

[English](README.md)

Diese Integration unterstützt ausschliesslich die Wandschalter **iBricks Cello V2** mit Display und vier physischen Tasten. Damit steuerst du Leuchten, Storen und Raumthermostate über Home Assistant. Der Cello Touch besitzt die dafür benötigte lokale REST-Schnittstelle nicht. Einrichtung und Betrieb laufen lokal über dein WLAN. Ein myiBricks-Konto oder eine Cloud-Verbindung brauchst du dafür nicht.

| Funktion am Cello | Darstellung in Home Assistant |
| --- | --- |
| Relais oder Dimmer | Eine Leuchte pro Ausgang mit Ein/Aus-Zustand, bei Dimmern zusätzlich mit Helligkeitsregler. Das eingebaute Nachtlicht ist standardmässig deaktiviert. |
| Store oder Rollo | Eine Store pro aktivem Kanal. 0 % bedeutet geschlossen, 100 % offen. Die verfügbaren Bedienelemente richten sich nach den Befehlen und der Kalibrierung des Kanals. |
| Raumthermostat | Isttemperatur, Solltemperatur und die vom aktiven Regler gemeldeten Heiz- oder Kühlmodi. Unterstützt das Gerät die Sollwertvorgabe, lassen sich 16 bis 28 °C in Schritten von 0,5 °C einstellen. |
| Raumsensoren | Einzelne Sensoren für die gemeldete Raumtemperatur (°C), relative Luftfeuchte (%) und Umgebungshelligkeit (Cello-Skala). Neu erkannte Sensoren sind standardmässig deaktiviert. Auf der Geräteseite kannst du jeden gewünschten Messwert aktivieren. Auch ein Cello, der ausschliesslich diese Messwerte liefert, lässt sich hinzufügen. |
| Zentralbefehle | «Alles aus», «Alle Storen auf» und «Alle Storen ab» sind standardmässig deaktivierte Schalter. Beim Einschalten senden sie den jeweiligen Befehl einmal und springen wieder auf «Aus». |

## Jeden Cello V2 mit dem WLAN verbinden

Für jeden Schalter, der noch nicht in deinem Heim-WLAN ist, gehst du mit dem Handy direkt zum Schalter.

1. Halte die beiden unteren Tasten mindestens drei Sekunden lang gedrückt und wähle auf dem Display **Handy koppeln**.
2. Scanne den ersten QR-Code, um das Handy mit dem temporären WLAN des Schalters zu verbinden. Meldet das Handy «Kein Internet», bleib verbunden. Scanne den zweiten QR-Code, um die lokale Einrichtungsseite zu öffnen.
3. Tippe auf **Jetzt erledigen**, wähle dein Heim-WLAN und gib das WLAN-Passwort ein. Tippe auf **Speichern** und dann auf **Neu starten**. Die Registrierung bei der myiBricks-Cloud kannst du überspringen.

Wiederhole das bei den übrigen Schaltern. Sobald sie im WLAN sind, kann Home Assistant sie erkennen. [Bebilderte Anleitung von iBricks](https://www.ibricks.ch/cellov2webmanual)

## Kompatibilität

Benötigt Home Assistant Core 2026.8.0 oder neuer. Getestet mit Core 2026.8.0 und 2026.11.3. Die lokale Schnittstelle sitzt in der **V2-Schalteroberfläche**. Das Unterteil bestimmt, welche Verbraucher und Eingänge angeschlossen sind. [iBricks-Vergleich der Schalteroberflächen](https://www.ibricks.ch/hubfs/Vergleich%20Cello%20Oberfl%C3%A4chen.pdf?hsLang=de-ch)

| Unterteil | Funktion der Hardware | Was Home Assistant bei gemeldetem Kanal bereitstellt |
| --- | --- | --- |
| 1R1S1H | Ein Schaltausgang, eine Store, Raumthermostat | Eine Leuchte, eine Store und ein Thermostat |
| 2R1H | Zwei Schaltausgänge, Raumthermostat | Bis zu zwei Leuchten und ein Thermostat |
| 2S | Zwei unabhängige Storen oder Rollos | Eine Store pro aktivem Kanal |
| S36TX | Wechselschaltung mit externem Tastereingang | Den Relaisausgang als Leuchte |
| DIM | Dimmer für Netzspannung | Eine Leuchte mit Helligkeitsregler |
| HLK | Heizungs-, Kühlungs- und Lüftungsregler | Ein Thermostat bei aktivem Heiz- oder Kühlregler |
| LED12V | LED-Bänder, auch RGBW und einstellbare Weisstöne | Helligkeitsregler pro gemeldetem Dimmkanal |
| DALI | Dimmer für DALI-Leuchten | Helligkeitsregler pro gemeldetem Dimmkanal |

**RS485, DMX und MOD (Modbus)** sind projektspezifische Unterteile. Meldet ihre lokale REST-Schnittstelle bekannte Relais-, Dimmer-, Storen-, Thermostat- oder Sensorkanäle, übernimmt Home Assistant diese wie oben beschrieben. Für besondere Busadressen oder Funktionen ist die Dokumentation der jeweiligen Anlage nötig. [iBricks-Katalog, Seiten 11–13](https://www.ibricks.ch/hubfs/Cello%20V2%20Katalog%20A4%20Short%20V1%20Web.pdf?hsLang=de-ch#page=11)

In einer realen Installation wurden die Unterteile 1R1S1H, 2R1H, 2S und S36TX erkannt. Automatisierte Tests prüfen zusätzlich Beispieldaten für DIM, LED12V und DALI mit dem Standard-Dimmkanal. Für weitere Kombinationen aus Unterteil und Firmware kannst du dein eigenes Modul prüfen. Öffne `http://<cello-ip>/rest` für Zustände und Messwerte und `http://<cello-ip>/help` für Befehle. Home Assistant muss die private IPv4-Adresse des Cellos per HTTP erreichen können.

<!-- ha-marketplace:exclude-start -->

## Installation

[iBricks Cello im eigenen Home Assistant Marketplace öffnen](https://my.home-assistant.io/redirect/marketplace_repository/?owner=youcloud-GmbH&repository=ha-ibricks-cello&category=integration)

Öffne in Home Assistant ab 2026.11 **Einstellungen → Marketplace (Marktplatz)**. Falls die Suche nach **iBricks Cello** keinen Treffer liefert, füge unter **Über Link hinzufügen** das Repository `youcloud-GmbH/ha-ibricks-cello` hinzu. Verbinde GitHub, falls du dazu aufgefordert wirst. Öffne die Integration und wähle **Installieren**. Starte Home Assistant neu, falls es dich dazu auffordert. [Marketplace-Anleitung](https://www.home-assistant.io/integrations/marketplace/#custom-repositories)

Unter Home Assistant 2026.8 bis 2026.10 kannst du das Projekt in HACS als benutzerdefiniertes Repository vom Typ **Integration** hinzufügen. [In HACS öffnen](https://my.home-assistant.io/redirect/hacs_repository/?owner=youcloud-GmbH&repository=ha-ibricks-cello&category=integration)

Für die manuelle Installation kopierst du `custom_components/ibricks_cello` aus diesem Repository in den Ordner `custom_components` deines Home-Assistant-Konfigurationsverzeichnisses. Starte Home Assistant anschliessend neu.

<!-- ha-marketplace:exclude-end -->

## Cellos einrichten

1. Öffne **Einstellungen → Geräte & Dienste → Integration hinzufügen**, wähle **iBricks Cello** und bestätige die automatische Erkennung. Diesen Schritt brauchst du pro Installation nur einmal.
2. Auf der Geräteseite eines erkannten Cellos findest du seine Entitäten. Dort kannst du einzelne Raumsensoren, das Nachtlicht und die Zentralbefehle aktivieren. Vorhandene Sensoreinstellungen bleiben bei Updates erhalten. Möchtest du die Zentralbefehle im ganzen Haus nur einmal anzeigen, aktiviere sie bei einem einzigen Cello.

Home Assistant erfährt die aktuelle IP-Adresse über DHCP oder über aktive Client-Tracker einer vorhandenen UniFi-Integration. Die Gerätekennung aus der REST-Antwort muss zur beobachteten MAC-Adresse passen. Dadurch bleiben die Entitäten auch nach einem IP-Wechsel demselben Cello zugeordnet. Fehlt ein Modul, wähle **Integration hinzufügen → iBricks Cello** erneut und suche seine MAC-Adresse in der Liste beobachteter Geräte. Fehlt es auch dort, prüfe, ob Home Assistant DHCP-Meldungen oder den UniFi-Client sieht und das Modul im Netzwerk erreicht.

## Licht schalten

Home Assistant kann Relais-, Dimmer- und einfache Storenbefehle sofort senden, wenn es den Cello in den letzten drei Sekunden bestätigt hat und die IP-Adresse weiterhin eindeutig zur MAC-Adresse passt. Andernfalls prüft HA das Gerät vor dem Senden. Bei widersprüchlicher Zuordnung blockiert es den Befehl.

Bei Relais und Dimmern übernimmt HA den Gerätestatus aus der Befehlsantwort, wenn sie vollständig ist und den gewünschten Zustand bestätigt. Bei leerer, unvollständiger oder veralteter Antwort fragt HA den Status separat ab. Sobald der vorherige Befehl bestätigt ist, kann der nächste Tastendruck am selben Cello verarbeitet werden.

## Storenhöhe und Lamellenneigung

Der Cello meldet die Höhe in `act_pos` und die Lamellenstellung in `act_lam`. Home Assistant fragt den Zustand im Ruhezustand etwa alle zwei Sekunden ab, während einer gemeldeten Fahrt etwa jede Sekunde. Bei 2S und 1R1S1H mit Firmware 1.1.2920 rechnet die Integration den gemeldeten Schliessgrad in Prozent offen um.

Für Zwischenhöhen nutzt die Integration die gemeldete Position, die kalibrierten Fahrzeiten und die Befehle Auf, Ab und Stopp. Wenn du den Regler während der Fahrt verschiebst, vergleicht Home Assistant das neue Ziel mit der gemeldeten Öffnung. Liegt das Ziel in Fahrtrichtung, fährt die Store bis zum neuen Ziel weiter. Liegt es hinter ihr, wechselt sie die Richtung. Einen bereits gesendeten Stopp wartet die Integration vor dem Richtungswechsel ab.

Ein Neigungsregler setzt eine gültige Neigungsrückmeldung, Öffnungs- und Schliesszeiten der Lamellen von jeweils höchstens zehn Sekunden und dieselben drei Befehle voraus. Die Integration bewegt die Lamellen für die berechnete Dauer und liest die erreichte Stellung zurück. Bei kurzen Bewegungen beeinflusst die WLAN-Laufzeit die Genauigkeit. Fehlt ein Regler, prüfe die Kalibrierung dieses Kanals am Cello.

## Apple Home (optional)

Wenn du die Geräte auch in Apple Home bedienen möchtest, gib ihre Entitäten über die HomeKit Bridge von Home Assistant frei. [Anleitung zur HomeKit Bridge](https://www.home-assistant.io/integrations/homekit/)

## Umstieg von 1.x

Ab Version 2.x werden Relais als native Leuchten eingerichtet. Die bisherigen Auf/Stopp- und Ab/Stopp-Taster werden durch Storen-Entitäten ersetzt. Passe Automationen an, die alte Schalter oder Taster ansprechen. Bestehende «Schalter als X»-Helfer funktionieren nach dem Upgrade mit ihrem bisherigen Cello-Schalter weiter.

Um einen einfachen, nicht invertierten Leuchten-Helfer zu ersetzen, öffne **Einstellungen → Geräte & Dienste → iBricks Cello** und wähle beim betreffenden Cello **Konfigurieren**. Wähle den Helfer aus und prüfe die angezeigten Entitäts-IDs. Erst wenn du bestätigst, wird die Helfer-Leuchte zur nativen Cello-Leuchte. Sie behält ihre ID und ihre Einstellungen. Automationen, die diese Leuchte verwenden, funktionieren weiter. Der Assistent entfernt den gewählten Helfer, seinen alten Quellschalter und die in der Vorschau aufgeführte separate Cello-Leuchte. Verweise auf entfernte Entitäten musst du anpassen. Für weitere Helfer kannst du den Vorgang wiederholen. Bereits übernommene Leuchten sind fertig eingerichtet.

Hast du das frühere MAC-basierte YAML-Relaispaket eingerichtet, entferne darin die Konfiguration für jene Cellos, die diese Integration übernehmen soll.

## Fehler melden

Nenne Cello-Modell, Firmware, Home-Assistant-Version und den betroffenen Kanal oder Befehl. Falls ein Statusbeispiel nötig ist, reicht der betroffene Kanal mit anonymisierten Kennungen. Eine vollständige `/rest`-Antwort kann WLAN-Name, Gerätekennung und Hauscode enthalten. [Problem melden](https://github.com/youcloud-GmbH/ha-ibricks-cello/issues)

## Lizenz

Copyright © 2026 youcloud GmbH. Das Projekt steht unter GPL-3.0-only. [Lizenztext](LICENSE)
