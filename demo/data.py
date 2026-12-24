"""The made-up music. Every artist, album, song and podcast in here is invented, so the demo shows nobody's real library.

An album is (title, type, when, songs, state). `when` is a year, or "-12d" for twelve days ago, or "+20d" for twenty days
from now. `state` says how much of it you have:

- "all": every song, lossless
- "hires": every song, 24-bit
- "some": most of it, with a few songs missing
- "none": known about, nothing owned
- "mp3": every song, but lossy (192 kbit/s)
- "mp3hi": every song, lossy at 320 kbit/s
"""
from __future__ import annotations

# (name, followed, [albums])
LIBRARY = [
    ("Hollow Kettle Choir", True, [("Slow Steam", "album", 2018, 10, "all"), ("Porcelain Weather", "album", 2021, 11, "hires"),
                                   ("Whistle, Then Wait", "album", "-24d", 9, "some"), ("Saucer Songs", "ep", 2023, 4, "none")]),
    ("Velka Sundry", True, [("Orchard Static", "album", 2016, 12, "all"), ("Night Bus Botany", "album", 2019, 10, "all"),
                            ("Marigold Protocol", "album", 2022, 11, "some"), ("Pressed Flowers", "single", "+19d", 3, "none")]),
    ("Saltglass Motel", True, [("Vacancy Sign", "album", 2017, 9, "all"), ("Pool Closed for Winter", "album", 2020, 12, "all"),
                               ("Room Eleven", "album", "-6d", 10, "all"), ("Ice Machine", "single", 2024, 2, "all")]),
    ("Juniper Vaudeville Dept.", False, [("Matinee for Moths", "album", 2015, 13, "mp3"), ("The Understudy", "album", 2019, 11, "some"),
                                         ("Curtain Money", "album", 2023, 10, "none")]),
    ("Nine Paper Herons", True, [("Fold Along the Dotted", "album", 2019, 8, "hires"), ("Estuary", "album", 2022, 9, "hires"),
                                 ("Wading Light", "album", "+33d", 10, "none"), ("Origami Tide", "ep", 2021, 5, "all")]),
    ("Ferro & the Night Ferries", False, [("Last Crossing", "album", 2014, 11, "all"), ("Harbourmaster", "album", 2018, 10, "all"),
                                          ("Low Water Hymns", "album", 2022, 12, "some")]),
    ("Quillfen", True, [("Marsh Radio", "album", 2020, 10, "all"), ("Reedwork", "album", 2023, 8, "all"),
                        ("Peat & Copper", "album", "-48d", 11, "none")]),
    ("Amber Tollbooth", False, [("Exact Change", "album", 2012, 12, "mp3hi"), ("Carpool Lane", "album", 2016, 10, "some")]),
    ("Dovetail Arcade", False, [("Extra Life", "album", 2018, 14, "all"), ("Attract Mode", "album", 2021, 12, "all"),
                                ("Coin Door", "ep", 2024, 5, "none")]),
    ("Mossweather", True, [("Damp Cartography", "album", 2017, 7, "all"), ("Fern Index", "album", 2020, 8, "hires"),
                           ("Spore Season", "album", "-71d", 9, "some")]),
    ("The Lantern Cartographers", False, [("Maps of Small Towns", "album", 2013, 11, "all"), ("Compass Rot", "album", 2017, 10, "none"),
                                          ("Legend and Scale", "album", 2021, 9, "all")]),
    ("Rue Ostrander", False, [("Tin Ceiling", "album", 2019, 10, "all"), ("Letters to the Landlord", "album", 2022, 12, "some")]),
    ("Copperplate Summer", False, [("Penmanship", "album", 2015, 9, "mp3"), ("Blotting Paper", "album", 2018, 10, "none")]),
    ("Glasshouse Relay", True, [("Condensation", "album", 2021, 10, "all"), ("Tomato Signal", "album", 2024, 11, "all"),
                                ("Grow Lamp", "single", "-11d", 2, "none")]),
    ("Yusra Vail", True, [("Salt Lines", "album", 2020, 11, "hires"), ("Every Window Facing East", "album", 2023, 12, "hires"),
                          ("Small Hours", "ep", "-33d", 6, "all")]),
    ("Bramble Radio", False, [("Thicket Broadcast", "album", 2014, 13, "all"), ("Blackberry Frequency", "album", 2017, 12, "some")]),
    ("Low Tide Almanac", False, [("Spring Neap", "album", 2016, 8, "all"), ("Brine", "album", 2019, 9, "all"),
                                 ("Littoral", "album", 2022, 10, "none")]),
    ("Kestrel Nine", False, [("Thermals", "album", 2018, 10, "all"), ("Hover", "album", 2023, 11, "some")]),
    ("Pale Orchid Transit", False, [("Platform Two", "album", 2020, 9, "all"), ("Delayed by Blossom", "album", 2024, 10, "none")]),
    ("Sundial Mechanics", True, [("Noon Repair", "album", 2017, 10, "all"), ("Shadow Clock", "album", 2021, 9, "all"),
                                 ("Gnomon", "album", "+47d", 8, "none")]),
    ("Wren Okabe", False, [("Kitchen Demos", "album", 2019, 8, "mp3hi"), ("Paper Boats", "album", 2022, 10, "all")]),
    ("Oddment Harbor", False, [("Flotsam Suite", "album", 2016, 12, "all"), ("Bottle Post", "album", 2020, 11, "some")]),
]

# Artists the demo's "catalogues" know about and your library doesn't. Search finds them on the Add page.
CATALOGUE = [
    ("Cinder Postcards", [("Wish You Were Warmer", "album", 2019, 10), ("Return Address", "album", 2022, 11), ("Stamp Collection", "ep", 2024, 5)]),
    ("Harbor Lights Index", [("Appendix of Buoys", "album", 2018, 9), ("Fog Glossary", "album", 2023, 10)]),
    ("Moth Lantern", [("Porch Bulb", "album", 2020, 12), ("Dust on the Wing", "album", 2024, 9)]),
    ("Iris Meridian", [("Blue Hour Ledger", "album", 2021, 10), ("Aperture", "album", 2023, 11)]),
    ("The Sleeper Trains", [("Couchette", "album", 2017, 9), ("Arrivals at Dawn", "album", 2021, 10)]),
    ("Pocket Observatory", [("Small Telescopes", "album", 2022, 8), ("Perseids for One", "ep", 2024, 4)]),
    ("Tadpole Senate", [("Order in the Pond", "album", 2023, 11)]),
]

# This one isn't on the pretend Soulseek at all, so the demo can show the Tidal fallback.
TIDAL_ONLY = ("Tadpole Senate", "Order in the Pond")

PICKS_ARTISTS = [("Cinder Postcards", "Return Address", "Saltglass Motel"), ("Moth Lantern", "Porch Bulb", "Mossweather"),
                 ("Iris Meridian", "Blue Hour Ledger", "Yusra Vail"), ("Pocket Observatory", "Small Telescopes", "Nine Paper Herons"),
                 ("The Sleeper Trains", "Couchette", "Ferro & the Night Ferries"), ("Harbor Lights Index", "Fog Glossary", "Low Tide Almanac")]

# what you play, for "Because you play ..." and the order of the Player card
PLAYS = {"Saltglass Motel": 412, "Yusra Vail": 355, "Hollow Kettle Choir": 290, "Nine Paper Herons": 241, "Mossweather": 198,
         "Velka Sundry": 176, "Ferro & the Night Ferries": 121, "Low Tide Almanac": 88, "Quillfen": 64, "Dovetail Arcade": 51,
         "Glasshouse Relay": 33, "Sundial Mechanics": 27}

# (show, episodes, on the card, words for episode titles)
PODCASTS = [
    ("The Midnight Allotment", 24, True, ["Frost on the Beans", "The Shed Key", "Night Watering", "A Marrow Too Far", "Slug Treaty",
                                          "Compost Confessions", "The Other Plot", "Seed Catalogue", "Who Moved the Scarecrow", "Harvest Moon"]),
    ("Signal Box Stories", 41, False, ["The 4:40 That Never Came", "Level Crossing", "Semaphore", "Lost Property", "Points Failure",
                                       "The Stationmaster's Dog", "Night Mail", "Branch Line", "Whistle Code", "End of the Platform"]),
    ("Slow Ferry Radio", 12, False, ["Departures", "Car Deck", "The Purser", "Fog Horn", "Vending Machine Dinner", "Island Time"]),
]
# folders "found" in the podcasts folder that aren't shows yet
PODCAST_FOLDERS = [("Lighthouse Keeping", 17, 640_000_000), ("Kitchen Table Physics", 9, 310_000_000)]

_FIRST = ["Paper", "Copper", "Quiet", "Borrowed", "Lantern", "Salt", "Orchard", "Second", "Winter", "Marigold", "Harbour", "Glass",
          "Slow", "Sunday", "Velvet", "Northern", "Pocket", "Amber", "Folding", "Hollow", "Tin", "Morning", "Low", "Juniper"]
_SECOND = ["Lanterns", "Weather", "Stairs", "Postcards", "Machines", "Tide", "Garden", "Radio", "Arithmetic", "Ferry", "Window",
           "Season", "Letters", "Orbit", "Kettle", "Maps", "Hours", "Signals", "Meadow", "Engine", "Ribbon", "Harbour", "Index", "Rain"]
_SHAPES = ["{a} {b}", "{b}", "The {a} {b}", "{a} {b}", "{b} for Two", "Near the {b}", "{b} at Dusk", "{a} {b}", "Under the {b}",
           "{b} (Reprise)", "Little {b}", "{a} Hour"]


def song_titles(rng, n: int) -> list[str]:
    """n made-up song titles that don't repeat within an album."""
    out: list[str] = []
    while len(out) < n:
        t = rng.choice(_SHAPES).format(a=rng.choice(_FIRST), b=rng.choice(_SECOND))
        if t not in out:
            out.append(t)
    return out
