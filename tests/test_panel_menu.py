"""Etap B: the menu has four places and no page becomes unreachable."""

import re
from pathlib import Path

STATIC = Path("app/static")
SCRIPTS = [*STATIC.glob("*.js"), *Path("app/modules").glob("*/static/index.js")]


def text(path):
    return Path(path).read_text(encoding="utf-8")


def registered_pages():
    ids = set()
    for script in SCRIPTS:
        ids |= set(re.findall(r"page\(\{id:'([a-z-]+)'", text(script)))
    workspace = text("app/modules/workspace/static/index.js")
    titles = re.search(r"const titles=\{([^}]*)\}", workspace).group(1)
    return ids | set(re.findall(r"([a-z-]+):'", titles))


def test_four_places_in_the_menu():
    shell = text(STATIC / "app.js")
    assert "const MAIN=['dashboard','locations','reports','settings'];" in shell
    assert "if(isAdmin())sdk.page({id:'settings'" in shell  # Użytkownik has no Ustawienia


def test_every_page_has_a_way_in():
    shell = text(STATIC / "app.js")
    listed = set(re.findall(r"([a-z-]+):'", shell[shell.index("const SETTINGS=") :]))
    parents = set(
        re.findall(r"([a-z-]+):'", re.search(r"const PARENT=\{([^}]*)\}", shell).group(1))
    )
    reachable = {"dashboard", "locations", "reports", "settings", "my-notifications"}
    missing = registered_pages() - reachable - listed - parents
    assert not missing, missing


def test_user_can_press_the_teraz_buttons():
    rule = text(STATIC / "css/pages.css")
    for action in ("now-ack", "now-all", "now-fold", "location-open"):
        assert f':not([data-action="{action}"])' in rule, action


def test_shell_has_way_back_and_own_notifications():
    page = text(STATIC / "index.html")
    assert 'id="breadcrumb-parent"' in page and 'id="mine"' in page


def test_location_page_is_one_place_with_tabs():
    shell = text(STATIC / "app.js")
    assert (
        "location:'locations'" in shell and "'location'," in shell
    )  # parent and open to Użytkownik
    workspace = text("app/modules/workspace/static/index.js")
    assert (
        "if(name==='location-open'){locationFilter=id;return navigate('location/'+id);}"
        in workspace
    )
    tabs = re.search(r"function placeTabs\(id\)\{(.*?)\n\}", workspace, re.S).group(1)
    assert "sdk.isAdmin()?['ustawienia'" in tabs  # Użytkownik nie dostaje zakładki Ustawienia
    rule = text(STATIC / "css/pages.css")
    for action in ("place-tab", "place-open", "place-back"):
        assert f':not([data-action="{action}"])' in rule, action


def test_probe_state_does_not_take_camera_faults():
    workspace = text("app/modules/workspace/static/index.js")
    summary = re.search(r"function probeSummary\(p\)\{(.*?)\n\}", workspace, re.S).group(1)
    assert "place?.level" not in summary and "place.level" not in summary


def test_teraz_cards_are_not_given_the_list_index():
    # Array.map passes the index as a second argument; nowCard(item, here) must not get it.
    workspace = text("app/modules/workspace/static/index.js")
    assert ".map(nowCard)" not in workspace
    assert "here=here===true;" in workspace
