# Day-Trader-Skill mit Spielgeld

Skill: github.com/Jakeschincariol/day-trader-skill (MIT, 11 Skills), installiert in `.claude/skills/`.

## Spielgeld-Konto
- `trader/config.json`: Budget 5.000 $, `"paper": true`, max. 50 $ Verlust pro Trade, max. 150 $ Tagesverlust, max. 3 Trades/Tag
- `trader/portfolio.json`: 5.000 $ Cash, keine Positionen
- **Kein Broker angebunden.** Das Ticket nennt zwar „Alpaca", aber es gibt keinen Alpaca-Zugang – „Ausführen" heißt hier nur: Kauf mit dem aktuellen Kurs in `portfolio.json` verbuchen.

## Ablauf eines Spieltrades
US-Börse: 15:30–22:00 Uhr deutscher Zeit. Einstiege erst ab 15:45 (Opening Range).

1. `/trader-scanner` – Ausbrüche über die Opening Range finden
2. `/trader-news` – Nachrichten zur Aktie
3. `/trader-entry` – Einstiegssignal abwarten
4. `/trader-exit` – Stop und Ziel festlegen
5. `/trader-timemachine` – 10.000 simulierte Tagesverläufe: Wie oft Ziel, wie oft Stop?
6. `/trader-budget` – Stückzahl berechnen
7. `/trader-risk` – PASS oder BLOCK
8. Ticket ansehen, „yes" tippen → Claude verbucht den Spielkauf:
   `ticket.py result --index 1 --status placed --filled-qty N --filled-price KURS`
9. `/trader-alerts` – Stop, Ziel, glattstellen um 21:55 Uhr; Verkauf mit `ticket.py fill … --side sell`

Kontostand jederzeit: `trader/portfolio.json` bzw. `ticket.py log`.

## Trade-Republic-Simulator (automatisch, Echtzeit)
- Start: `caffeinate -i python3 tr_sim.py run` – Dashboard: http://localhost:8765
- Signale: Opening-Range-Breakout des Skills auf 135 liquiden US-Aktien (Yahoo-Kurse)
- Ausführung: Live-Geld/Brief in EUR von Lang & Schwarz (Handelsplatz von Trade Republic), 1 € je Order, ganze Stücke
- Nur Aktien, die bei L&S gefunden werden und deren Kurs passt (`trader/tr_sim/ls_map.json`)
- Stop = Mitte der Opening Range, Ziel = 2R, glattstellen 21:55 Uhr; max. 50 € Risiko je Trade
- Auswertung: `python3 tr_sim.py stats`, Rohdaten in `trader/tr_sim/state.json`
