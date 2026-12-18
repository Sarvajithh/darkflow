from handlers.site import handler, site_file


def test_paths_map_to_files_and_data_is_cached_briefly():
    assert site_file("/") == ("index.html", "text/html; charset=utf-8", "public, max-age=300")
    assert site_file("/data/winter-map.json")[2] == "public, max-age=60"
    assert site_file("/config.json")[2] == "public, max-age=60"
    assert site_file("/app.js")[1].startswith("text/javascript")


def test_only_known_files_are_served():
    assert site_file("/../secrets.txt") is None
    assert site_file("/data/../../x.json") is None
    assert site_file("/notes.txt") is None


def test_writes_are_refused():
    assert handler({"requestContext": {"http": {"method": "POST"}}, "rawPath": "/"}, None)["statusCode"] == 405
