"""Etap B: the menu has four places and no page becomes unreachable."""

import re
from pathlib import Path

STATIC = Path("app/static")
SCRIPTS = [*STATIC.glob("*.js"), *Path("app/modules").glob("*/static/*.js")]


def text(path):
    return Path(path).read_text(encoding="utf-8")


def workspace_text():
    # The workspace module is split into parts (etap D); index.js imports them.
    return "\n".join(text(f) for f in sorted(Path("app/modules/workspace/static").glob("*.js")))


def registered_pages():
    ids = set()
    for script in SCRIPTS:
        ids |= set(re.findall(r"page\(\{id:'([a-z-]+)'", text(script)))
    workspace = workspace_text()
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
    workspace = workspace_text()
    assert (
        "if(name==='location-open'){S.locationFilter=id;return navigate('location/'+id);}"
        in workspace
    )
    tabs = re.search(r"function placeTabs\(id\)\{(.*?)\n\}", workspace, re.S).group(1)
    assert "sdk.isAdmin()?['ustawienia'" in tabs  # Użytkownik nie dostaje zakładki Ustawienia
    rule = text(STATIC / "css/pages.css")
    for action in ("place-tab", "place-open", "place-back"):
        assert f':not([data-action="{action}"])' in rule, action


def test_probe_state_does_not_take_camera_faults():
    workspace = workspace_text()
    summary = re.search(r"function probeSummary\(p\)\{(.*?)\n\}", workspace, re.S).group(1)
    assert "place?.level" not in summary and "place.level" not in summary


def test_teraz_cards_are_not_given_the_list_index():
    # Array.map passes the index as a second argument; nowCard(item, here) must not get it.
    workspace = workspace_text()
    assert ".map(nowCard)" not in workspace
    assert "here=here===true;" in workspace


def test_workspace_parts_are_wired():
    """Every part index.js imports exists, and every function or value a part takes from W
    is put on W by some part; a missing one would only fail when its button is pressed."""
    folder = Path("app/modules/workspace/static")
    entry = text(folder / "index.js")
    parts = re.findall(r"from '\./([a-z]+\.js)'", entry)
    assert parts and all((folder / p).exists() for p in parts)
    assert sorted(parts + ["index.js"]) == sorted(p.name for p in folder.glob("*.js"))
    given, taken = set(), set()
    for name in [*parts, "index.js"]:
        body = text(folder / name)
        for block in re.findall(r"Object\.assign\(W,\{([^}]*)\}\)", body):
            given |= {x.strip() for x in block.split(",") if x.strip()}
        taken |= set(re.findall(r"(\w+)=\(\.\.\.a\)=>W\.\1\(\.\.\.a\)", body))
        taken |= set(re.findall(r"\bW\.(\w+)\(", body))
        for block in re.findall(r"const \{([^}]*)\}=W;", body):
            taken |= {x.strip() for x in block.split(",") if x.strip()}
    assert taken - given == set()


def test_incidents_are_grouped_by_place_and_urgency():
    page = text("app/modules/alarms/static/index.js")
    assert "const rank=i=>i.closed_at?2:i.acknowledged_at?1:0;" in page
    assert "grouped(items.slice(0,50))" in page and 'class="incident-group"' in page
    # One search field: the page's own form tells the shell not to add another.
    assert 'id="alarm-filter" class="toolbar" data-own-search' in page
    assert "$('#page-body [data-own-search]')" in text(STATIC / "app.js")


def test_irreversible_actions_are_not_next_to_edit():
    workspace = workspace_text()
    clients = re.search(r"S\.page==='organizations'\) html=(.*)", workspace).group(1)
    assert "W.fold('org-more:'" in clients
    assert clients.index("archive-organization") > clients.index("'Więcej'")
    notify = text("app/modules/notifications/static/index.js")
    assert "if(name==='notify-disable')return formDialog('Wyłącz odbiorcę'" in notify


def test_every_page_says_what_it_is_for():
    for path in [
        STATIC / "app.js",
        STATIC / "users.js",
        *Path("app/modules").glob("*/static/index.js"),
    ]:
        for match in re.finditer(r"sdk\.page\(\{id:'([a-z-]+)'(.*?)\}\);", text(path), re.S):
            assert "description:'" in match.group(2), match.group(1)
    # Workspace pages take their description from one map; each of them must be in it.
    workspace = text("app/modules/workspace/static/index.js")
    described = re.search(r"description:\{(.*?)\}\[id\]", workspace).group(1)
    for page in ["dashboard", "organizations", "events", "locations", "devices", "probes"]:
        assert re.search(rf"\b{page}:'[^']+'", described), page


def test_text_under_12px_only_in_labels():
    small = []
    for css in Path("app/static/css").glob("*.css"):
        for line in text(css).splitlines():
            size = re.search(r"font-size: ?(\d+(?:\.\d+)?)px", line)
            if size and float(size.group(1)) < 12:
                small.append(line.split("{")[0].strip())
    # Only short labels (brand, menu, footer, table headers), the print-out and the probe's
    # own terminal screen may be smaller than 12 px.
    labels = {".eyebrow", "th", ".page-footer", ".probe-screen", ".nav-item small", ".brand small"}
    labels |= {".nav-group-label", ".sidebar-bottom small", ".operator::before", "@media print"}
    assert set(small) <= labels, small
