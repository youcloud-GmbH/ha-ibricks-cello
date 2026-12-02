# Offene Punkte

## Herstellerantwort zu weiteren Cello-V2-Modulen

Die Anfrage an iBricks ist versendet. Sobald die Antwort vorliegt, die bestätigten Fähigkeiten sowohl im Home-Assistant-Plugin als auch in iDeheim umsetzen. Pro Modell und Firmware anhand der lokalen REST-Schnittstelle prüfen, welche Funktionen sich lesen und welche sich steuern lassen.

- Für LED12V, DIM und DALI klären, welche Ausgänge Helligkeit, RGB, einen separaten Weisskanal oder Farbtemperatur unterstützen. Für jeden bestätigten Farbmodus die Erkennung, den aktuellen Farbwert, die Schreibbefehle und die Wertebereiche festhalten.
- Bei Storen die Bedeutung der Endwerte, native Befehle für Zielhöhe und Lamellenwinkel sowie die Erkennung von Storen ohne Lamellen prüfen. Die zeitgesteuerte Ansteuerung in HA berücksichtigen, wenn ein Modell nur Fahr- und Stoppbefehle unterstützt.
- Für HLK, S36TX und weitere von iBricks genannte Unterteile die vorhandenen Ausgänge, Eingänge und Betriebsarten abgleichen. Für RS485-, DMX- und MOD-Varianten klären, welche angeschlossenen Funktionen über den Cello lokal erreichbar sind.
- Angaben zu lokalen Statusmeldungen und empfohlenen Abfrageintervallen für beide Projekte auswerten. Anonymisierte Beispiele von `/rest` und `/help` nach Modell und Firmware als Testfälle verwenden.

Unabhängig von der Herstellerantwort ist in HA noch zu prüfen, ob die Fahranzeige bei erreichter Endlage wie in iDeheim korrigiert werden soll.
