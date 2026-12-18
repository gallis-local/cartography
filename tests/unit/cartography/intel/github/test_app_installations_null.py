from cartography.intel.github import app_installations


def test_transform_skips_null_installation_entries():
    result = app_installations.transform(
        [None, {"id": 7, "app_slug": "x"}, None],
        "https://github.com/gallis-local",
    )

    assert len(result) == 1
    assert result[0]["installation_id"] == 7
