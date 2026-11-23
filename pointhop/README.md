# Pointhop

Finds the cheapest way to fly when each leg can be a separate ticket ("self-transfer"),
and each ticket can be paid with points or cash. Ranks every combination by real cost,
counting points at the value you set.

## Run it

**On a Mac:** double-click `Start Pointhop.command`. The first time, it sets itself up (and may ask
to install Apple's developer tools, which include Python). Your browser then opens the app.
If macOS says it can't open the file, right-click it, choose Open, then Open again.

**By hand** (Python 3.10+):

```
pip install -r requirements.txt
python app.py
```

Then open http://127.0.0.1:5050

## Use it from your phone

### Option A: through your Mac (best for real airline searches)

1. Install Tailscale (free) on your Mac and your phone from tailscale.com or the App Store,
   and sign in with the same account on both.
2. On the Mac, double-click `Start Pointhop for phone.command`. The window shows a web address
   and a password.
3. On your phone, with Tailscale switched on, open that address and enter the password
   (any username). Tap Share, then Add to Home Screen to get an app icon.

The Mac must be on, and the window must stay open. It keeps the Mac awake while it runs.

### Option B: on Render (works with your Mac off)

1. Make a free GitHub account, create a new **private** repository, and upload everything in this
   folder (drag the files onto the repository page).
2. Make a free Render account, choose New, then Blueprint, and pick that repository.
   Render reads `render.yaml` and asks you to type an `APP_PASSWORD`.
3. When it finishes, open the `onrender.com` address it gives you on your phone.

On the free plan the app goes to sleep after 15 quiet minutes, so the first visit after that
takes about a minute. Airline sites often block cloud servers, so real award searches may only
work through Option A.

## Round trips

Fill in **Return** to search both ways. Each direction is its own self-transfer search, so the
outbound and return can use different connection cities and different ways to pay. Pointhop
picks the best pair whose return leaves after you land, and checks your points balances against
both directions together. Switch between Outbound and Return to choose a different trip for
either one; the total updates as you go. A round trip takes about twice as long to search, and
the cash lookup limit is split between the two directions.

## Real data sources

- **Cash fares:** Google Flights, through the free `flights` package. Turns on automatically.
- **Award prices:** seats.aero, with your own Pro API key (personal, non-commercial use, about
  1,000 calls a day). Get the key at seats.aero/settings, then add it as a setting called
  `SEATS_AERO_KEY` (on Render: your service → Environment). Never put the key in these files.
  seats.aero prices are cached, so each result says how long ago it was checked.

Whatever isn't connected is filled with clearly labeled sample data.

## What's here

| Path | What it does |
|---|---|
| `app.py` | The web server: reads the search form, runs one search (or two for a round trip), and serves the page |
| `engine/search.py` | Picks connection cities, asks each data source for flights, joins tickets with safe connection times, prices and ranks trips, and pairs outbound and return trips |
| `engine/programs.py` | Airline programs, Chase / Capital One transfer partners, and the "can I pay for this with my balances?" check |
| `engine/airports.py` | Airport list and the connection cities worth trying |
| `providers/` | Data sources. `sample.py` is made-up data; real airline searchers go here |
| `engine/models.py` | The shared shapes: a flight, a ticket (`Offer`), a connection, a trip |
| `static/` | The search page: `index.html` (layout), `app.css` (look), `app.js` (behavior) |
| `tests/` | Engine, data source and web API tests |

## Checking changes

```
pip install -r requirements-dev.txt
python -m unittest discover -s tests -t .
ruff check .
```

GitHub runs both on every push (`.github/workflows/checks.yml`).

## Adding a real data source

Write a class in `providers/` with a `name` and a
`search(origin, destination, day, cabin)` method that returns `Offer` objects for one ticket.
Register it in `AVAILABLE` in `app.py`, then start the app with, for example,
`POINTHOP_PROVIDERS=united,sample python app.py`.

Rules every airline searcher follows:

- It searches only when you run a search, and uses `Polite` to space requests out.
- If the site shows a CAPTCHA or blocks the request, it raises `Blocked` and that airline is
  skipped for the rest of the search. It never tries to get past bot protection.
- It never logs in to your frequent-flyer accounts.

## Know before you book

- Separate tickets mean that if your first flight is late and you miss the second, the second
  airline owes you nothing. Leave plenty of time (default minimum: 3 hours).
- You collect bags and check in again at each connection, so you may need a visa for that country.
- Transfer ratios in `engine/programs.py` were checked in November 2026. Confirm award space on the
  airline's site before you transfer points; transfers usually can't be undone.
