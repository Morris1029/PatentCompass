"""Adopt the exact fixture requested by an acceptance script."""


def adopt_sample(request, path, project, version, **filters):
    selection = request("POST", path + "/explore", {
        "version": version, "scope": project["scope_version_id"], "search_scope": "dataset",
        "mode": "keywords", **filters})
    if not selection["count"]:
        raise RuntimeError("Empty acceptance sample")
    saved = request("POST", path + "/explore/scope", {
        "operation": "replace", "selection_id": selection["id"],
        "expected_revision": project["revision"], "expected_scope_version_id": project["scope_version_id"],
        "confirmed": True, "confirm_all": True})
    if saved["new_version"] != str(version) or saved["new_count"] != selection["count"]:
        raise RuntimeError("Adopted sample does not match the requested fixture")
    return {"id": saved["scope_version_id"], "confirmed": True, "number": saved["number"],
            "application_count": saved["new_count"]}
