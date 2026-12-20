import hashlib

from conftest import OWNER_KEY


def test_wsgi_upload_limit_includes_exact_length(deployed, library):
    app, _, _ = deployed
    client = app.test_client()
    contents = (library[0] / "trips/norway/fjord.jpg").read_bytes()
    app.config["MAX_CONTENT_LENGTH"] = len(contents)

    def upload(data):
        return client.put(
            "/_/api/v1/sources/" + hashlib.sha256(data).hexdigest(),
            data=data,
            headers={"Authorization": "Bearer " + OWNER_KEY},
            environ_overrides={"wsgi.input_terminated": True},
        )

    assert upload(contents).status_code == 201
    assert upload(contents + b"x").status_code == 413
