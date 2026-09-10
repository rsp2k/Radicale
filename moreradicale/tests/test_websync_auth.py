# This file is part of Radicale - CalDAV and CardDAV server
# Copyright 2026 Ryan Malloy and contributors
#
# This library is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This library is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Radicale.  If not, see <http://www.gnu.org/licenses/>.

"""
WebSocket handshake credentials must be validated.

Regression for an authentication bypass in the /.websync upgrade path:
_authenticate_first_message decoded the username out of a Basic
Authorization header and returned it as authenticated WITHOUT ever
checking the password. Any client that could open the socket could
subscribe to any user's change feed - including usernames that did not
exist - even with [websync] require_auth = True.

The username half of a Basic header is attacker-controlled input, not an
authentication result. These tests pin that distinction.
"""

import base64
import os
import tempfile

# moreradicale.asgi builds an Application at import time, which creates the
# configured storage folder. Point it somewhere writable before importing,
# otherwise collection fails trying to mkdir the production default.
# (That import-time side effect is a wart in asgi.py, noted not fixed here -
# the uvicorn entry point depends on the module-level singletons.)
_TMP = tempfile.mkdtemp(prefix="moreradicale-wsauth-")
_CFG = os.path.join(_TMP, "config")
with open(_CFG, "w") as _f:
    _f.write("[storage]\nfilesystem_folder = %s\n" % os.path.join(_TMP, "collections"))
os.environ["MORERADICALE_CONFIG"] = _CFG

from moreradicale import asgi  # noqa: E402


def _basic(user, password):
    token = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    return {b"authorization": ("Basic %s" % token).encode()}


class TestExtractBasicCredentials:
    """The decoder must surface the password, not just the username."""

    def test_returns_both_halves(self):
        assert asgi._extract_basic_credentials(
            _basic("alice", "s3cret")) == ("alice", "s3cret")

    def test_password_containing_colons_is_preserved(self):
        assert asgi._extract_basic_credentials(
            _basic("alice", "a:b:c")) == ("alice", "a:b:c")

    def test_empty_password_is_still_returned_for_the_backend_to_reject(self):
        # Returning ("alice", "") and letting the auth backend refuse it is
        # correct; silently treating it as success is what caused the bypass.
        assert asgi._extract_basic_credentials(_basic("alice", "")) == ("alice", "")

    def test_missing_header_returns_none(self):
        assert asgi._extract_basic_credentials({}) is None

    def test_non_basic_scheme_returns_none(self):
        assert asgi._extract_basic_credentials(
            {b"authorization": b"Bearer abc.def"}) is None

    def test_malformed_base64_returns_none(self):
        assert asgi._extract_basic_credentials(
            {b"authorization": b"Basic !!!not-base64!!!"}) is None

    def test_value_without_a_colon_returns_none(self):
        token = base64.b64encode(b"nocolon").decode()
        assert asgi._extract_basic_credentials(
            {b"authorization": ("Basic %s" % token).encode()}) is None

    def test_empty_username_returns_none(self):
        assert asgi._extract_basic_credentials(_basic("", "pw")) is None

    def test_decoder_never_yields_a_bare_username(self):
        """The shape that made the bypass possible must be impossible.

        The old helper returned a str. If this ever returns a str again,
        a caller can mistake it for an authenticated identity.
        """
        result = asgi._extract_basic_credentials(_basic("alice", "s3cret"))
        assert not isinstance(result, str)
        assert isinstance(result, tuple) and len(result) == 2


class TestHandshakeAuthGoesThroughTheBackend:
    """Both credential paths must funnel into one validator."""

    def test_both_paths_call_validate_credentials(self):
        import inspect
        src = inspect.getsource(asgi._authenticate_first_message)
        # The header path and the in-band path must each validate.
        assert src.count("_validate_credentials") >= 2, (
            "handshake and in-band auth must both validate; found %d call(s)"
            % src.count("_validate_credentials"))

    def test_username_is_never_returned_without_validation(self):
        """No path may return a Basic-derived username directly."""
        import inspect
        src = inspect.getsource(asgi._authenticate_first_message)
        assert "return await _validate_credentials(*basic)" in src, \
            "the Basic handshake path must validate before returning"
