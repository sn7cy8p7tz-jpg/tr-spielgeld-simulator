# TR-Spielgeld-Simulator

Testet den [Day-Trader-Skill](https://github.com/Jakeschincariol/day-trader-skill) (MIT, Jake Schincariol)
mit echten Marktdaten und **Spielgeld** – so, als würde man bei Trade Republic handeln. Kein echtes Geld,
kein Broker, kein Login, keine Anlageberatung.

- **Signale:** Opening-Range-Breakout-Scanner des Skills auf 135 liquiden US-Aktien (Yahoo-Kurse)
- **Prognose vor jedem Kauf:** Time Machine des Skills (10.000 simulierte Tagesverläufe) + News-Monitor
- **Ausführung:** Live-Geld/Brief in EUR von Lang & Schwarz (Handelsplatz von Trade Republic),
  1 € Fremdkostenpauschale je Order, ganze Stücke; nur Aktien, die dort gefunden werden
- **Ausstieg:** Stop = Mitte der Opening Range, Ziel = 2R, glattstellen 15:55 New York
- **Spielgeld-Konto:** `trader/tr_sim/konto.json` (Startkapital, Risiko je Trade, Trades/Tag, Tagesverlust)
- **Dashboard:** GitHub Pages (`docs/`), aktualisiert alle 5 Minuten während des US-Handels

Läuft automatisch über GitHub Actions (`.github/workflows/simulator.yml`) an US-Handelstagen.
Lokal: `python3 tr_sim.py run` → http://localhost:8765 · Auswertung: `python3 tr_sim.py stats`

Die Kursdaten von Yahoo und Lang & Schwarz sind frei zugänglich, aber inoffiziell und können verzögert sein.
