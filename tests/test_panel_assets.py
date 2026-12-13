import re


def build(env):
    page = env.client.get("/").text
    found = set(re.findall(r"\?v=([0-9a-f]{12})", page))
    assert len(found) == 1, "the page must name exactly one build"
    return found.pop()


def test_page_names_one_build_for_styles_and_script(env):
    page = env.client.get("/").text
    assert "%BUILD%" not in page
    value = build(env)
    assert f"/static/styles.css?v={value}" in page
    assert f"/static/app.js?v={value}" in page


def test_page_is_always_revalidated(env):
    assert env.client.get("/").headers["Cache-Control"] == "no-cache"


def test_versioned_files_are_kept_and_unversioned_are_revalidated(env):
    value = build(env)
    for path in ("/static/styles.css", "/static/app.js", "/modules/workspace/assets/index.js"):
        assert "immutable" in env.client.get(f"{path}?v={value}").headers["Cache-Control"]
        assert env.client.get(path).headers["Cache-Control"] == "no-cache"
    # an address carrying another build is never trusted as permanent
    assert (
        env.client.get("/static/styles.css?v=000000000000").headers["Cache-Control"] == "no-cache"
    )


def test_stylesheet_is_one_layered_bundle_and_old_address_still_works(env):
    css = env.client.get("/static/styles.css").text
    assert css.startswith("@layer legacy, tokens, base, layout, components, pages;")
    for layer in ("tokens", "layout", "components", "pages"):
        assert f"@layer {layer} {{" in css
    assert env.client.get("/static/app.css").text == css


def test_module_scripts_are_addressed_with_the_same_build(operator):
    value = build(operator)
    for item in operator.client.get("/api/v1/modules").json():
        if item["ui"]:
            assert item["ui"].endswith(f"?v={value}")
