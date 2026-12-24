# The demo

This is Cadence you can hand to someone. It's the real web UI, but everything behind it is made up: the artists, the albums, the covers, the podcasts and the player card. You can search, get an album, delete songs, sync the card and add a show, and nothing real happens.

## What a visitor gets

- Their own copy of the library, made when they open the first page. What they change stays theirs.
- Two albums already coming in, and a card waiting to sync.
- "Downloads" that are a timer. A song turns up every couple of seconds.
- A `Demo` tag next to the logo, with "Start over" in it.

A copy is thrown away after three hours without a click, and there are 150 at most. Restarting the container resets everyone.

## What it can't do

It doesn't have your library, your database, your keys or a `cadence serve` to talk to. `demo/pretend.py` answers in serve's place and only writes to the visitor's copy. It doesn't fetch anything from the internet either, and uploads are off.

## Running it

```sh
pip install -e '.[web]' pillow
python -m demo                      # http://127.0.0.1:8484
```

On a Docker host:

```sh
docker compose -f demo/compose.yaml up -d --build      # http://127.0.0.1:8107
```

If you put it on a different address, set `CADENCE_DEMO_HOSTS` to that hostname. The Trash buttons only answer at home addresses and the names listed there.

## When the web UI changes

The demo runs whatever's in `cadence/web`, so new looks come along when you rebuild. A new button that asks `serve` for something needs an answer in `demo/pretend.py`, or it'll say it isn't in the demo.
