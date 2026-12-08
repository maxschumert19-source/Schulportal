# Schulportal – Python/Flask-Prototyp

## Start in VS Code (Windows)

1. Python 3.10 oder neuer installieren.
2. Diesen Ordner in VS Code öffnen.
3. Im Terminal ausführen:

```powershell
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

4. Im Browser `http://127.0.0.1:5000` öffnen.

## Demo-Zugänge

- Lehrer: `lehrer` / `Lehrer123!`
- Schüler: `schueler` / `Schueler123!`
- Weiterer Schüler: `mia` / `Mia12345!`

Die Demo-Zugänge sind nur zum Ausprobieren. Ändere sie vor jeder echten Nutzung.

## Enthalten

- Lehrer- und Schülerlogin mit getrennten Rollen
- Notenbuch mit Durchschnittsanzeige und Gewichtungseingabe
- Anwesenheitsliste: anwesend, fehlt, entschuldigt, verspätet
- Tests und Klassenarbeiten mit Sichtbarkeit „angekündigt“ oder „nur Lehrer“
- Klassenbuch mit Unterrichtsthemen und Hausaufgaben
- Mitteilungen für Klassen
- Dunkelblaues, responsives Webdesign
- SQLite-Datenbank, Passwort-Hashing und einfache CSRF-Prüfung

## Wichtige Grenzen

Dies ist ein Lern- und Demonstrationsprototyp, **keine fertige Schulsoftware für echte Schülerdaten**.
Vor einem echten Einsatz braucht es unter anderem eine Prüfung und Freigabe durch die Schulleitung bzw. den Schulträger, Datenschutz- und Sicherheitskonzept nach DSGVO, sichere Benutzerverwaltung, Passwortänderung/Zurücksetzen, HTTPS, Backups, Protokollierung, Lösch- und Aufbewahrungsregeln sowie Tests. Die App ist aktuell nicht für den öffentlichen Internetbetrieb abgesichert.

Die Datenbank `schulportal.db` wird automatisch beim ersten Start erstellt. Lösche sie nur, wenn du die Demo-Daten zurücksetzen möchtest.
