"""The label of a remote job open to the home country names the profile's home country, not Spain."""

from __future__ import annotations

from ultron.exports import view_model


# Live (campaign E11): every confirmed-remote row of a Germany profile was labelled "Remote · Spain" in the
# workbook and the HTML report, because the label of the remote_spain code was fixed text.
def test_the_label_names_the_home_country():
    assert view_model.remote_label("remote_spain", "germany") == "Remote · Germany"
    assert view_model.remote_label("remote_spain", "spain") == "Remote · Spain"
    assert view_model.remote_label("remote_spain") == "Remote · Home country"
    assert view_model.remote_label("remote_eu", "germany") == "Remote · EU"
    assert view_model.remote_label("bogus", "germany") == ""


def test_run_home_country_reads_the_profile_snapshot():
    run = {"profile_snapshot": {"criteria": {"location_scope": {"preferred": ["Germany", "Berlin"]}}}}
    assert view_model.run_home_country(run) == "germany"
    assert view_model.run_home_country({"profile_snapshot": {"criteria": {}}}) == ""
    assert view_model.run_home_country({}) == ""
