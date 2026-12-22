#!/usr/bin/python
"""Deleting a sample or a family is its own button and route, and the edit dialog only saves.

Deleting used to be a checkbox in the edit dialog that `explore.modifySample` and
`explore.modifyFamily` acted on by its presence alone, so a plain "Submit Changes" could
delete. The delete routes are `explore.delete_sample` and `explore.delete_family`; the edit
routes ignore the old fields. The edit dialog also takes a component (#453).
"""

import re

import pytest

JOB_ID = "6ab3b4131eeeb027e04b57ae"
SAMPLE_ID = 0
FAMILY_ID = 1


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    """The captured corpus, plus the write calls these tests look at."""
    backend = corpus_mcrit
    backend.writes = []

    def deleteSample(sample_id):
        backend.writes.append(("deleteSample", sample_id, {}))
        return JOB_ID

    def deleteFamily(family_id, keep_samples=False):
        backend.writes.append(("deleteFamily", family_id, {"keep_samples": keep_samples}))
        return JOB_ID

    def modifySample(sample_id, **kwargs):
        backend.writes.append(("modifySample", sample_id, kwargs))
        return {"message": "Sample modified."}

    def modifyFamily(family_id, **kwargs):
        backend.writes.append(("modifyFamily", family_id, kwargs))
        return {"message": "Family modified."}

    backend.deleteSample = deleteSample
    backend.deleteFamily = deleteFamily
    backend.modifySample = modifySample
    backend.modifyFamily = modifyFamily
    return backend


def flashes(client):
    with client.session_transaction() as test_session:
        return [message for _, message in test_session.get("_flashes", [])]


def schedules_a_deletion(response):
    assert response.status_code == 302
    assert f"/data/jobs/{JOB_ID}" in response.headers["Location"]


class TestDeleteSample:

    def test_it_schedules_the_deletion_and_lands_on_the_job(self, client, as_role, fake_mcrit):
        as_role("contributor")

        response = client.post("/explore/deleteSample", data={"sample_id": str(SAMPLE_ID)})

        schedules_a_deletion(response)
        assert fake_mcrit.writes == [("deleteSample", SAMPLE_ID, {})]

    def test_a_visitor_cannot_use_it(self, client, as_role, fake_mcrit):
        as_role("visitor")

        response = client.post("/explore/deleteSample", data={"sample_id": str(SAMPLE_ID)})

        assert response.status_code == 403
        assert fake_mcrit.writes == []

    @pytest.mark.parametrize("sample_id", ["", "x", "99999"])
    def test_an_unknown_sample_is_not_deleted(self, client, as_role, fake_mcrit, sample_id):
        as_role("contributor")

        response = client.post("/explore/deleteSample", data={"sample_id": sample_id})

        assert response.status_code == 302
        assert fake_mcrit.writes == []

    def test_a_get_is_not_allowed(self, client, as_role, fake_mcrit):
        as_role("contributor")

        assert client.get("/explore/deleteSample?sample_id=0").status_code == 405
        assert fake_mcrit.writes == []

    def test_a_stale_edit_form_posting_sample_delete_deletes_nothing(self, client, as_role, fake_mcrit):
        as_role("contributor")

        response = client.post("/explore/modifySample", data={"sample_id": str(SAMPLE_ID), "sample_delete": "on"})

        assert response.status_code == 302
        assert "deleteSample" not in [call[0] for call in fake_mcrit.writes]


class TestDeleteFamily:

    def test_it_keeps_the_samples_when_asked_to(self, client, as_role, fake_mcrit):
        as_role("contributor")

        response = client.post("/explore/deleteFamily", data={"family_id": str(FAMILY_ID), "family_keeping_samples": "on"})

        schedules_a_deletion(response)
        assert fake_mcrit.writes == [("deleteFamily", FAMILY_ID, {"keep_samples": True})]

    def test_it_deletes_the_samples_when_the_box_is_not_ticked(self, client, as_role, fake_mcrit):
        as_role("admin")

        response = client.post("/explore/deleteFamily", data={"family_id": str(FAMILY_ID)})

        schedules_a_deletion(response)
        assert fake_mcrit.writes == [("deleteFamily", FAMILY_ID, {"keep_samples": False})]

    def test_a_visitor_cannot_use_it(self, client, as_role, fake_mcrit):
        as_role("visitor")

        response = client.post("/explore/deleteFamily", data={"family_id": str(FAMILY_ID)})

        assert response.status_code == 403
        assert fake_mcrit.writes == []

    def test_an_unknown_family_is_not_deleted(self, client, as_role, fake_mcrit):
        as_role("contributor")

        response = client.post("/explore/deleteFamily", data={"family_id": "99999"})

        assert response.status_code == 302
        assert fake_mcrit.writes == []

    def test_a_stale_edit_form_posting_family_delete_deletes_nothing(self, client, as_role, fake_mcrit):
        as_role("contributor")

        response = client.post("/explore/modifyFamily", data={"family_id": str(FAMILY_ID), "family_delete": "on"})

        assert response.status_code == 302
        assert "deleteFamily" not in [call[0] for call in fake_mcrit.writes]


def edit_form(sample, **changes):
    """What the edit dialog posts for `sample`, with `changes` made; an unticked box is absent."""
    form = {"sample_id": str(sample.sample_id), "sample_family_name": sample.family,
            "sample_version": sample.version, "sample_component": sample.component or ""}
    if sample.is_library:
        form["sample_is_library"] = "on"
    return {**form, **changes}


class TestEditSampleComponent:

    def test_a_changed_component_is_sent(self, client, as_role, fake_mcrit):
        as_role("contributor")
        sample = fake_mcrit.getSampleById(SAMPLE_ID)

        client.post("/explore/modifySample", data=edit_form(sample, sample_component="libfoo"))

        [(name, sample_id, sent)] = fake_mcrit.writes
        assert (name, sample_id) == ("modifySample", SAMPLE_ID)
        assert sent["component"] == "libfoo"
        assert sent["family_name"] is None and sent["version"] is None

    def test_an_unchanged_component_is_not_sent(self, client, as_role, fake_mcrit):
        as_role("contributor")
        sample = fake_mcrit.getSampleById(SAMPLE_ID)

        client.post("/explore/modifySample", data=edit_form(sample, sample_component=sample.component or ""))

        assert fake_mcrit.writes == []


TRASH = re.compile(r'data-bs-target="#delete(Sample|Family)Modal"')


def trash_buttons(response, kind):
    return [match for match in TRASH.findall(response.get_data(as_text=True)) if match == kind]


@pytest.mark.parametrize("path, kind", [
    ("/explore/samples", "Sample"),
    ("/explore/samples/0", "Sample"),
    ("/explore/families", "Family"),
    ("/explore/families/1", "Family"),
])
class TestTheTrashButton:

    def test_a_contributor_sees_it_and_the_dialog(self, client, as_role, fake_mcrit, path, kind):
        as_role("contributor")

        response = client.get(path)

        assert response.status_code == 200
        assert trash_buttons(response, kind)
        assert f'id="delete{kind}Modal"' in response.get_data(as_text=True)

    def test_a_visitor_does_not(self, client, as_role, fake_mcrit, path, kind):
        as_role("visitor")

        response = client.get(path)

        assert response.status_code == 200
        assert not trash_buttons(response, kind)


@pytest.mark.parametrize("path", ["/explore/samples", "/explore/samples/0", "/explore/families"])
def test_the_edit_dialogs_only_save(client, as_role, fake_mcrit, path):
    as_role("contributor")

    html = client.get(path).get_data(as_text=True)

    for gone in ("sample_delete", "family_delete", "toggle_delete_"):
        assert gone not in html
    assert html.count('id="editSampleModal"') <= 1


@pytest.mark.parametrize("path", ["/explore/samples", "/explore/samples/0"])
def test_the_sample_dialog_has_a_component_field_filled_from_the_button(client, as_role, fake_mcrit, path):
    as_role("contributor")

    html = client.get(path).get_data(as_text=True)

    assert 'name="sample_component"' in html and 'id="sample_component"' in html
    assert re.search(r'id="sample_component"[^>]*maxlength="64"', html)
    assert "data-bs-component=" in html


def test_the_cross_compare_dialog_still_goes_back_to_its_job(client, as_role, fake_mcrit):
    from fixtureData import job_id_of
    as_role("contributor")
    job_id = job_id_of("cross_compare")

    html = client.get(f"/data/result/{job_id}").get_data(as_text=True)

    assert 'name="sample_component"' in html
    assert re.search(r'name="redirection_job_id"[^>]*value="%s"' % job_id, html)
    assert "sample_delete" not in html


@pytest.mark.parametrize("path, field", [("/explore/deleteSample", "sample_id"), ("/explore/deleteFamily", "family_id")])
@pytest.mark.parametrize("value", [None, "", "-1", "1.5", " 1", "1_0", "one", "999999", "9" * 40])
def test_an_id_the_backend_does_not_know_deletes_nothing(client, as_role, fake_mcrit, path, field, value):
    as_role("contributor")

    response = client.post(path, data={} if value is None else {field: value})

    assert response.status_code == 302
    assert fake_mcrit.writes == []
    assert any("Nothing was deleted" in message for message in flashes(client))


@pytest.mark.parametrize("path, field", [("/explore/deleteSample", "sample_id"), ("/explore/deleteFamily", "family_id")])
def test_a_delete_without_the_csrf_token_is_refused(app, client, as_role, fake_mcrit, path, field):
    as_role("contributor")
    app.config["WTF_CSRF_ENABLED"] = True

    assert client.post(path, data={field: "1"}).status_code == 400
    assert fake_mcrit.writes == []


@pytest.mark.parametrize("path, form", [
    ("/explore/modifySample", {"sample_id": "1", "sample_delete": "", "sample_version": "new"}),
    ("/explore/modifyFamily", {"family_id": "1", "family_delete": "", "family_keeping_samples": "", "family_new_name": "new"}),
])
def test_an_old_pages_delete_box_is_refused_and_said_so(client, as_role, fake_mcrit, path, form):
    as_role("contributor")

    client.post(path, data=form)

    assert fake_mcrit.writes == []
    assert fake_mcrit.writes == []
    assert any("Nothing was deleted or changed" in message for message in flashes(client))


def test_a_component_can_be_cleared(client, as_role, fake_mcrit):
    as_role("contributor")
    sample = fake_mcrit.getSampleById(1)
    sample.component = "loader"

    client.post("/explore/modifySample", data={"sample_id": "1", "sample_component": ""})

    assert [kwargs["component"] for _, _, kwargs in fake_mcrit.writes] == [""]


@pytest.mark.parametrize("path, sample_id", [("/explore/samples", 0), ("/explore/search?query=zeus", 3), ("/data/result/cross", 0)])
def test_a_sample_row_shows_its_component(client, as_role, fake_mcrit, path, sample_id):
    from fixtureData import job_id_of
    as_role("visitor")
    cross = path == "/data/result/cross"
    fake_mcrit.getSampleById(sample_id).component = "<loader>"

    html = client.get(f"/data/result/{job_id_of('cross_compare')}" if cross else path).get_data(as_text=True)

    assert ("/ &lt;loader&gt;" if cross else "Component: &lt;loader&gt;") in html


def test_a_query_sample_cannot_be_deleted_by_its_negative_id(client, as_role, fake_mcrit):
    """int() would take "-1", and the backend deletes query samples by their negative ids."""
    as_role("contributor")
    fake_mcrit.getSampleById = lambda sample_id: fake_mcrit._samples[0]

    client.post("/explore/deleteSample", data={"sample_id": "-1"})

    assert fake_mcrit.writes == []


def test_the_unknown_family_is_neither_offered_nor_deleted(client, as_role, fake_mcrit):
    as_role("contributor")

    client.post("/explore/deleteFamily", data={"family_id": "0", "family_keeping_samples": ""})

    assert fake_mcrit.writes == []
    assert 'data-bs-familyid="0" data-bs-familyname="" data-bs-numsamples' not in client.get("/explore/families").get_data(as_text=True)
    assert "#deleteFamilyModal" not in client.get("/explore/families/0").get_data(as_text=True)


@pytest.mark.parametrize("path", ["/explore/samples", "/explore/samples/0", "cross_compare"])
def test_every_place_with_an_edit_button_has_a_trash_button_the_keyboard_reaches(client, as_role, fake_mcrit, path):
    from fixtureData import job_id_of
    as_role("contributor")
    url = f"/data/result/{job_id_of('cross_compare')}" if path == "cross_compare" else path

    html = client.get(url).get_data(as_text=True)

    assert re.search(r'<button type="button"[^>]*data-bs-target="#deleteSampleModal"', html)
    assert not re.search(r'<a [^>]*data-bs-target="#delete', html)


def test_a_visitor_gets_no_trash_on_a_cross_compare(client, as_role, fake_mcrit):
    from fixtureData import job_id_of
    as_role("visitor")

    html = client.get(f"/data/result/{job_id_of('cross_compare')}").get_data(as_text=True)

    assert 'data-bs-target="#deleteSampleModal"' not in html
