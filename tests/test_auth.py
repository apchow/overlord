import auth

ENV = {"OVERLORD_AUTH_USERS": "alice:pw1:acme|globex,root:pw2:*," + "bob:" + auth.hash_password("pw3") + ":acme"}


def test_disabled_by_default():
    assert not auth.auth_enabled({})
    assert auth.can_access(None, "anything", {})
    assert auth.can_create_clients(None, {})


def test_login_plain_and_hashed():
    assert auth.authenticate("alice", "pw1", ENV)
    assert auth.authenticate("bob", "pw3", ENV)
    assert not auth.authenticate("alice", "wrong", ENV)
    assert not auth.authenticate("nobody", "pw1", ENV)
    assert not auth.authenticate("", "", ENV)


def test_client_scoping():
    assert auth.can_access("alice", "globex", ENV)
    assert not auth.can_access("alice", "initech", ENV)
    assert not auth.can_access("bob", "globex", ENV)
    assert auth.can_access("root", "initech", ENV)
    assert not auth.can_access("ghost", "acme", ENV)
    assert auth.allowed_clients("bob", ["acme", "globex"], ENV) == ["acme"]


def test_only_admin_creates_clients():
    assert auth.can_create_clients("root", ENV)
    assert not auth.can_create_clients("alice", ENV)


def test_single_user_env_is_admin():
    env = {"OVERLORD_AUTH_USER": "boss", "OVERLORD_AUTH_PASSWORD": "x"}
    assert auth.authenticate("boss", "x", env) and auth.can_create_clients("boss", env)
