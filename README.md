# KI-Crawler-Monitor

Prüft die robots.txt und llms.txt der 1.000 größten Domains mit .de, .at und .ch (Tranco-Liste) und zählt, wie viele Websites KI-Crawler wie GPTBot, ClaudeBot, Google-Extended oder PerplexityBot sperren.

Ergebnisse: https://www.seo-head.de/ki-crawler-monitor/

```
python3 monitor.py                # neue Messung, schreibt data/ und page.html
python3 monitor.py --limit 50     # zum Testen
python3 monitor.py --render-only  # page.html aus der letzten Messung neu bauen
```

Nur Standardbibliothek, Python 3. Läuft bei mir einmal im Monat per Cron.

Der Parser folgt RFC 9309. „Gesperrt“ heißt: Startseite und eine Beispiel-URL sind für den Bot verboten. „Teilweise“ heißt: Es gibt Disallow-Regeln, die Startseite ist aber erreichbar.

Daten in `data/` unter CC BY 4.0, Code unter MIT.
