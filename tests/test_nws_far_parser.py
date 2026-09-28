"""
The NWS Flood Warning parser behind scripts/44.

The whole point of parsing product text instead of IEM's warning summary is
that the summary reports one severity per event and it is not the maximum:
a warning issued "minor" and upgraded to "moderate" mid-event reads as minor
there. Pinned here: mid-event upgrades survive, a cancellation ends the event
at the cancelling product, and ETNs reused across a new year are split.
"""

from importlib import import_module

import pandas as pd

nws = import_module("44_nws_false_alarm_rate")

MONTH = pd.Timestamp("2024-05-01")
FAR_FUTURE = pd.Timestamp("2030-01-01", tz="UTC")


def product(header_ddhhmm, segments):
    body = "\n\n$$\n\n".join(
        f"TXC113-011345-\n{p}\n{h}\n239 PM CDT\n\n* WHAT...flooding." for p, h in segments)
    return f"\x01\n503 \nWGUS44 KFWD {header_ddhhmm}\nFLWFWD\n\n{body}\n\n$$\n\x03"


NEW = ("/O.NEW.KFWD.FL.W.0112.240528T1400Z-240529T0900Z/",
       "/CART2.1.ER.240528T1323Z.240528T2000Z.240528T2320Z.NO/")
UPG = ("/O.EXT.KFWD.FL.W.0112.000000T0000Z-240529T1430Z/",
       "/CART2.2.ER.240528T1323Z.240528T2000Z.240528T2320Z.NO/")
EASE = ("/O.CON.KFWD.FL.W.0112.000000T0000Z-240529T1430Z/",
        "/CART2.1.ER.240528T1323Z.240528T2045Z.240529T0230Z.NO/")
CAN = ("/O.CAN.KFWD.FL.W.0112.000000T0000Z-240529T1430Z/",
       "/CART2.1.ER.240528T1323Z.240528T2045Z.240529T0230Z.NO/")
OTHER_POINT = ("/O.NEW.KFWD.FL.W.0114.240528T1600Z-240530T0700Z/",
               "/DALT2.1.ER.240528T1600Z.240529T0500Z.240530T0700Z.NO/")


def events(raw):
    return {e["lid"]: e for e in nws.build_events(nws.parse_segments(raw, MONTH), FAR_FUTURE)}


def test_mid_event_upgrade_is_kept():
    raw = (product("281329", [NEW, OTHER_POINT]) + product("281916", [UPG])
           + product("290202", [EASE]))
    ev = events(raw)["CART2"]
    assert ev["first_severity"] == 1
    assert ev["max_severity"] == 2, "the upgrade to moderate must not be lost"
    assert ev["mod_from"] == pd.Timestamp("2024-05-28 19:16", tz="UTC")
    assert ev["n_products"] == 3


def test_segments_pair_with_their_own_point():
    ev = events(product("281329", [NEW, OTHER_POINT]))
    assert set(ev) == {"CART2", "DALT2"}
    assert ev["DALT2"]["etn"] == 114 and ev["CART2"]["etn"] == 112


def test_cancellation_ends_the_event_at_the_cancelling_product():
    ev = events(product("281329", [NEW]) + product("290500", [CAN]))["CART2"]
    assert ev["end"] == pd.Timestamp("2024-05-29 05:00", tz="UTC")


def test_future_start_and_issuance_are_kept_apart():
    ev = events(product("281329", [NEW]))["CART2"]
    assert ev["issued"] == pd.Timestamp("2024-05-28 13:29", tz="UTC")
    assert ev["start"] == pd.Timestamp("2024-05-28 14:00", tz="UTC")
    assert ev["mod_from"] is None


def test_reused_etn_in_a_new_year_is_a_new_event():
    jan = pd.Timestamp("2025-01-01")
    segs = (nws.parse_segments(product("281329", [NEW]), MONTH)
            + nws.parse_segments(product("051200", [NEW]), jan))
    evs = [e for e in nws.build_events(segs, FAR_FUTURE) if e["lid"] == "CART2"]
    assert len(evs) == 2


def test_non_warning_vtec_is_ignored():
    advisory = ("/O.NEW.KFWD.FL.Y.0020.240528T1400Z-240529T0900Z/",
                "/CART2.N.ER.240528T1323Z.240528T2000Z.240528T2320Z.NO/")
    assert nws.parse_segments(product("281329", [advisory]), MONTH) == []
