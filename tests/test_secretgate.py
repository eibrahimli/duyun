"""Tests for the secret gate (design §6, plan Task 3).

Every secret sample is assembled at runtime, from `fake_secret` or from split
fragments, so no literal in this file matches `./check`'s patterns.
"""
from __future__ import annotations

import base64
import json
import os
import random
import string
import time
import unittest

from project_memory.secretgate import LABELS, find_secret
from tests.helpers import TempProject, fake_secret

_ALNUM = string.ascii_letters + string.digits
_KINDS = ("anthropic", "github", "aws", "slack", "private_key", "url_credentials", "bearer", "random")


def _chars(rng: random.Random, n: int, alphabet: str = _ALNUM) -> str:
    return "".join(rng.choice(alphabet) for _ in range(n))


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _jwt(rng: random.Random) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64url(json.dumps({"sub": _chars(rng, 12), "iat": 1765000000}).encode())
    return header + "." + body + "." + _chars(rng, 43, _ALNUM + "-_")


def _positives() -> list[tuple[str, str, str]]:
    """(text, planted value, expected label), freshly assembled."""
    rng = random.Random(20261212)  # seeded: the same samples on every run
    out: list[tuple[str, str, str]] = []
    labels = {
        "anthropic": "token", "github": "token", "aws": "token", "slack": "token",
        "bearer": "token", "private_key": "private key",
        "url_credentials": "credentials in URL", "random": "high-entropy string",
    }
    for kind in _KINDS:
        value = fake_secret(kind)
        out.append(("Remember this: " + value, value, labels[kind]))

    pw = "Sup3r" + "S3cret!"
    out.append(("DB_PASSWORD=" + pw, pw, "secret assignment"))
    pw = "hunter" + "2"
    out.append(("the staging password is " + pw, pw, "credential value"))

    tokens = [
        "gh" + "o_" + _chars(rng, 36),
        "github" + "_pat_" + _chars(rng, 40, _ALNUM + "_"),
        "np" + "m_" + _chars(rng, 36),
        "AI" + "za" + _chars(rng, 35, _ALNUM + "_-"),
        "s" + "k_" + "live_" + _chars(rng, 24),
        "s" + "k_" + "test_" + _chars(rng, 24),
        "r" + "k_" + "live_" + _chars(rng, 24),
        _jwt(rng),
    ]
    for value in tokens:
        out.append(("use " + value + " for the staging calls", value, "token"))

    for header in ("OPENSSH " + "PRIV" + "ATE KEY", "PGP " + "PRIV" + "ATE KEY BLOCK"):
        value = "-----BEGIN " + header + "-----"
        out.append((value + "\n" + _chars(rng, 64), value, "private key"))

    value = "Tr0ub" + "4dor&3"
    out.append(('{"password": "' + value + '"}', value, "secret assignment"))
    value = "Xy9" + _chars(rng, 12)
    out.append(("apiKey: " + value, value, "secret assignment"))
    value = "Q7" + _chars(rng, 14)
    out.append(("clientSecret=" + value, value, "secret assignment"))
    value = "Kp4" + _chars(rng, 12)
    out.append(("export SENTRY_DSN='" + value + "'", value, "secret assignment"))
    value = "mz" + "8Lq" + "!x"
    out.append(("the api key is " + value, value, "credential value"))
    value = "Corr3ct" + "-Horse"
    out.append(("passphrase -> " + value, value, "credential value"))
    value = "q" + "W3" + "rty" + "!9"
    out.append(("the password is `" + value + "`", value, "credential value"))
    value = "ad" + "min" + ":" + "S3cr" + "etPw"
    out.append(("postgres" + "://" + value + "@db.internal/app", value, "credentials in URL"))
    out.extend(_review_positives(rng))
    return out


def _review_positives(rng: random.Random) -> list[tuple[str, str, str]]:
    """Shapes the first independent review found getting through."""
    out: list[tuple[str, str, str]] = []
    pw = "Gh7" + _chars(rng, 9)
    out.append(("deploy --db-pass=" + pw + " --yes", pw, "secret assignment"))
    out.append(("deploy --dsn=" + pw, pw, "secret assignment"))
    out.append(("config['password'] = '" + pw + "'", pw, "secret assignment"))
    out.append(('os.environ["API_KEY"] = "' + pw + '"', pw, "secret assignment"))
    out.append(("API_KEY=\u00a0" + pw, pw, "secret assignment"))
    out.append(("API_KEY ?= " + pw, pw, "secret assignment"))
    out.append(("TOKEN += " + pw, pw, "secret assignment"))
    out.append(("SECRET := " + pw, pw, "secret assignment"))
    value = "$up3r" + _chars(rng, 8)
    out.append(('{"password": "' + value + '"}', value, "secret assignment"))
    value = "Xxxx9" + _chars(rng, 8)
    out.append(("DB_PASSWORD=" + value, value, "secret assignment"))
    out.append(("the password is: " + pw, pw, "credential value"))
    out.append(("password => " + pw, pw, "credential value"))
    out.append(("redis" + "://:" + pw + "@cache:6379", pw, "credentials in URL"))
    value = "MyExample" + "Pw9x"
    out.append(("https" + "://deploy:" + value + "@db.internal", value, "credentials in URL"))
    value = "BEA" + "RER " + _chars(rng, 30)
    out.append((value, value, "token"))
    value = _chars(rng, 18) + "xxxx" + _chars(rng, 18)
    out.append(("Bea" + "rer " + value, value, "token"))
    return out


class PositivesTest(unittest.TestCase):
    def test_positives(self) -> None:
        for text, _value, label in _positives():
            with self.subTest(label=label, text_length=len(text)):
                self.assertEqual(find_secret(text), label)

    def test_label_never_contains_value(self) -> None:
        for text, value, _label in _positives():
            found = find_secret(text)
            self.assertIsNotNone(found)
            self.assertIn(found, LABELS)
            # assertNotIn would print the value on failure.
            self.assertFalse(value in found, "label holds the planted value")

    def test_random_fake_is_high_entropy(self) -> None:
        for _ in range(200):
            self.assertEqual(find_secret(fake_secret("random")), "high-entropy string")

    def test_random_keys_mostly_caught(self) -> None:
        """Plain base62 keys with no context: the measured catch rate holds.

        Seeded, so the result is the same on every run. Measured rates are
        about 91 % (24 characters), 94 % (32) and 95.5 % (40).
        """
        rng = random.Random(20261212)
        for length, floor in ((24, 0.86), (32, 0.90), (40, 0.92)):
            keys = [_chars(rng, length) for _ in range(2000)]
            caught = sum(1 for k in keys if find_secret(k) == "high-entropy string")
            with self.subTest(length=length):
                self.assertGreaterEqual(caught / len(keys), floor, "caught %d of %d" % (caught, len(keys)))


_NEGATIVES = [
    # From the plan.
    "Use pnpm, not npm.",
    "tests need `STRIPE_KEY` from the team vault",
    "API_KEY=<your key>",
    "API_KEY=${API_KEY}",
    "AUTHOR=jane",
    "3f2a91c",
    "the token is stored in the vault",
    "useMemoizedCallbackHandler2",
    "2026-12-08T20:20+01:00",
    "t-9m4d",
    "feature-JIRA-1234-add-login-flow-v2",
    "src/components/ButtonGroup2.tsx",
    # Prefixes inside ordinary words (split: ./check itself has no word boundary).
    "run the task" + "-runner-for-the-monorepo-build target first",
    "the disk" + "-usage-report-generator-service runs nightly",
    "Use Bearer tokens for the internal API",
    "Use Bea" + "rer authentication-for-internal-services only",
    # Placeholders.
    "API_KEY=$API_KEY",
    "API_KEY=your-api-key-here",
    "API_KEY=your_api_key",
    "password: changeme123",
    "secret=********",
    "TOKEN=xxxxxxxxxxxx",
    "AWS_SECRET_ACCESS_KEY=...",
    "PASSWORD={{ db_password }}",
    "api key: <ask the platform team>",
    "use " + "AK" + "IA" + "IOSFODNN7" + "EXAMPLE" + " in the docs",
    "s" + "k_" + "live_" + "x" * 24,
    "postgres" + "://deploy:${DB_PASSWORD}@db.internal/app",
    "apiKey: process.env.API_KEY",
    "token = os.environ['GITHUB_TOKEN']",
    # Names and locations, not values.
    "password is required for the admin panel",
    "the secret: never commit .env files",
    "rotate the API key: ask the platform team",
    "auth: required",
    "token -> refresh",
    "PASS_RATE=95%",
    "BYPASS_CACHE=true",
    "postgres" + "://localhost:5432/app_dev",
    "git@github.com:acme/web.git",
    "ssh" + "://git@github.com/acme/web",
    # Commit ids, hashes and identifiers of every shape.
    "3f2a91c4b8e0d1f7a6c5b4e3d2c1b0a9f8e7d6c5",
    "123e4567-e89b-12d3-a456-426614174000",
    "MAX_RETRY_COUNT_FOR_PAYMENT_PROVIDER",
    "handle_authentication_response_callback_v2",
    "AbstractSingletonProxyFactoryBean",
    "ConfigurationPropertiesBindingPostProcessor",
    "XMLHttpRequestEventTargetV2",
    "getHTTPSConnectionPoolForURL",
    "OAuth2ClientCredentialsGrantFlow",
    "IPv6AddressParserTestCase",
    "MyComponentV2RendersCorrectlyInDarkMode3x",
    "TeresaPesticidalEnrol2018",
    "internationalization2024Localization",
    "docs/adr/0007-use-postgres-for-session-storage.md",
    "packages/web/src/pages/checkout/PaymentMethodSelector.test.tsx",
    "v1.24.3-rc.2+build.20261208",
    "Requires Node 20.11 or later; run `make lint` before pushing.",
    "Never call the billing API from tests — it charges real cards.",
    "Ölçü birimi: santimetr, çəki: kiloqram, Größe: über 30 Zeichen",
    # Shell defaults and YAML keys, from the first independent review.
    "PASSWORD=${DB_PASSWORD:-postgres}",
    "API_KEY=${API_KEY:?missing}",
    "export API_KEY=${API_KEY:-dev-key}",
    "password:\n  required: true",
    "token:\n  description: GitHub token",
    "auth:\n  enabled: true",
]

_WORDS = (
    "user account session token handler request response callback memo cache "
    "config builder factory provider service controller manager button group "
    "render dark mode light theme layout checkout payment invoice order cart "
    "product search filter query result error retry timeout stream buffer reader "
    "writer parser lexer node tree graph edge vertex queue stack event listener "
    "dispatch store state reducer action effect hook context router route page "
    "view model schema field value record entry index table column row migration"
).split()


def _identifiers(count: int) -> list[str]:
    """Seeded camelCase and PascalCase names, some with versions, years or acronyms."""
    rng = random.Random(1)
    names: set[str] = set()
    while len(names) < count:
        words = [rng.choice(_WORDS) for _ in range(rng.randint(3, 6))]
        first = words[0] if rng.random() < 0.5 else words[0].capitalize()
        name = first + "".join(w.capitalize() for w in words[1:])
        roll = rng.random()
        if roll < 0.2:
            name += str(rng.randint(0, 9))
        elif roll < 0.35:
            name += str(rng.randint(1990, 2030))
        elif roll < 0.5:
            name = name.replace(words[1].capitalize(), "V" + str(rng.randint(1, 99)) + words[1].capitalize(), 1)
        elif roll < 0.6:
            name = name.replace(words[1].capitalize(), words[1].upper(), 1)
        if len(name) >= 24:
            names.add(name)
    return sorted(names)


class NegativesTest(unittest.TestCase):
    def test_negatives(self) -> None:
        for text in _NEGATIVES:
            with self.subTest(text=text):
                self.assertIsNone(find_secret(text))

    def test_git_shas_pass(self) -> None:
        rng = random.Random(3)
        for _ in range(500):
            self.assertIsNone(find_secret("fixed in " + _chars(rng, 40, "0123456789abcdef")))
            self.assertIsNone(find_secret("fixed in " + _chars(rng, 7, "0123456789abcdef")))

    def test_programming_names_pass(self) -> None:
        flagged = [n for n in _identifiers(3000) if find_secret(n) is not None]
        self.assertEqual(flagged, [])

    def test_empty_and_odd_text(self) -> None:
        for text in ("", " ", "\n\n", "=", ":", "password", "password:", "API_KEY=", "\udcff\udcfe", "ə" * 50):
            with self.subTest(text=repr(text)):
                self.assertIsNone(find_secret(text))

    def test_long_text_is_fast_enough(self) -> None:
        text = ("useCallbackHandler" * 2000) + (" KEY" * 2000) + ("a" * 20000)
        self.assertIsNone(find_secret(text))
        for unit in ("password: " + "a." * 60 + " ", "KEY=" + "b-" * 60 + "\n", "token is xxxx" + "c" * 100 + " "):
            text = unit * (200_000 // len(unit))
            start = time.perf_counter()
            find_secret(text)
            self.assertLess(time.perf_counter() - start, 1.0, "200 KB took too long")


class EntropyRuleTest(unittest.TestCase):
    def test_hex_runs(self) -> None:
        rng = random.Random(4)
        sha256 = _chars(rng, 64, "0123456789abcdef")
        self.assertEqual(find_secret(sha256), "high-entropy string")
        self.assertIsNone(find_secret(_chars(rng, 31, "0123456789abcdef")))

    def test_digit_share_needs_two_groups(self) -> None:
        # One trailing year is a name; digits spread through the run are not.
        self.assertIsNone(find_secret("queueColumnEffectState2001"))
        self.assertEqual(find_secret("qu3ueColumnEff9ectState2001"), "high-entropy string")

    def test_case_switches_without_digits(self) -> None:
        rng = random.Random(5)
        value = "".join(rng.choice(string.ascii_lowercase) + rng.choice(string.ascii_uppercase) for _ in range(16))
        self.assertEqual(find_secret(value), "high-entropy string")

    def test_short_runs_ignored(self) -> None:
        rng = random.Random(6)
        self.assertIsNone(find_secret(_chars(rng, 23, string.ascii_lowercase + string.ascii_uppercase)))


def _tree(root: str) -> list[tuple[str, int, int]]:
    """Every path under root with its size and mtime, to show nothing was written."""
    out = []
    for folder, dirs, files in os.walk(root):
        for name in dirs + files:
            full = os.path.join(folder, name)
            st = os.lstat(full)
            out.append((os.path.relpath(full, root), st.st_size, st.st_mtime_ns))
    return sorted(out)


class EnvValuesTest(unittest.TestCase):
    """Values from the project's .env files are compared in memory only."""

    def setUp(self) -> None:
        self.rng = random.Random(20261213)

    def _pw(self) -> str:
        # Short enough that no other rule catches it on its own.
        return "Gh7" + _chars(self.rng, 5)

    def test_env_value_found(self) -> None:
        pw = self._pw()
        with TempProject(git=False) as p:
            p.write(".env", "DB_PASSWORD=" + pw + "\n")
            text = "staging uses " + pw + " for the admin login"
            self.assertIsNone(find_secret(text))
            self.assertEqual(find_secret(text, p.root), "value from .env")

    def test_short_lowercase_password_found_not_look_alikes(self) -> None:
        # REDIS_PASSWORD=willow: one character type is enough after a password name.
        def word(n: int) -> str:
            return _chars(self.rng, n, string.ascii_lowercase)

        pw, bare, low, title, alone, w1, w2, w3 = word(6), word(7), word(6), word(6), word(6), word(4), word(4), word(4)
        phrase = w1 + " " + w2 + " " + w3
        with TempProject(git=False) as p:
            p.write(".env", "\n".join([
                "REDIS_PASSWORD=" + pw,
                "PASSWORD=" + bare,
                "API_PASSWORD=" + title.capitalize(),  # Title case is one type too
                "REDIS_HOST=" + pw + "x",  # not a password name
                "SMTP_PASS=" + pw + "y",  # a PASS name still needs two types
                "ADMIN_PASSWORD=redacted",  # a placeholder word
                "password=" + low,  # a lowercase bare name reads like code
                "PWD=" + alone, "PASS=" + alone,  # never password names alone
                'SESSION_PASSWORD="' + phrase + '"',  # counts whole, not word by word
            ]) + "\n")
            for text in ("note: " + pw + " is set", "it is " + pw + ".", "(" + pw + ")", "use " + bare,
                         "use " + title.capitalize(), "say " + phrase):
                with self.subTest(text=text):
                    self.assertEqual(find_secret(text, p.root), "value from .env")
            for text in (pw + "s grow here", "un" + pw, pw + "2", pw + "x", pw + "y", "a redacted line",
                         "use " + low, "use " + title, "use " + alone, "say " + w1, "say " + w2 + " only"):
                with self.subTest(text=text):
                    self.assertIsNone(find_secret(text, p.root))

    def test_env_file_variants_found(self) -> None:
        values = [self._pw() for _ in range(9)]
        with TempProject(git=False) as p:
            p.write(".env", "\r\n".join([
                "# comment line",
                "export API_TOKEN=" + values[0],
                'SESSION_SECRET="' + values[1] + '"',
                "SIGNING_KEY='" + values[2] + "'",
                "WEBHOOK_SECRET=" + values[3] + "  # rotated monthly",
                'ESCAPED_SECRET="' + values[4] + '\\n' + values[5] + '"',  # a backslash-n escape
                "", ""]))
            p.write(".env.local", "LOCAL_PASSWORD=" + values[6] + "\n")
            p.write("apps/web/.env.production", "WEB_AUTH=" + values[7] + "\n")
            p.write(".env.staging", 'CERT_PASSPHRASE="line one\n' + values[8] + '\n"\n')  # spans lines
            for i, value in enumerate(values):
                with self.subTest(index=i):
                    self.assertEqual(find_secret("x " + value + " y", p.root), "value from .env")

    def test_odd_names_and_tokens_found(self) -> None:
        mixed = "Ab3" + _chars(self.rng, 9)
        with TempProject(git=False) as p:
            p.write(".env", "PGPASS2=" + mixed + "\n")
            self.assertEqual(find_secret("use " + mixed, p.root), "value from .env")

    def test_ordinary_values_never_block(self) -> None:
        env = "\n".join([
            "NODE_ENV=production", "PORT=3000", "AWS_REGION=us-east-1", "DEBUG=true",
            "APP_URL=https://app.example.com", "DB_HOST=db.internal", "PGHOST=postgres",
            "AUTH_PROVIDER=keycloak", "LOG_DIR=/var/log/checkout", "FEATURE_FLAGS=search,cart",
            "API_KEY=<your key>", "TOKEN=${GITHUB_TOKEN}", "SECRET=changeme", "EMPTY=", "JUST_A_NAME",
        ]) + "\n"
        text = ("Run in production on port 3000 in us-east-1 with DEBUG true; the app lives at "
                "https://app.example.com, the db at db.internal (postgres), auth by keycloak, "
                "logs in /var/log/checkout, flags search,cart. Never set API_KEY by hand.")
        with TempProject(git=False) as p:
            p.write(".env", env)
            self.assertIsNone(find_secret(text, p.root))

    def test_example_files_and_skipped_folders_ignored(self) -> None:
        values = [self._pw() for _ in range(5)]
        with TempProject(git=False) as p:
            p.write(".env.example", "DB_PASSWORD=" + values[0] + "\n")
            p.write(".env.sample", "DB_PASSWORD=" + values[1] + "\n")
            p.write(".env.template", "DB_PASSWORD=" + values[2] + "\n")
            p.write("node_modules/pkg/.env", "DB_PASSWORD=" + values[3] + "\n")
            p.write(".git/.env", "DB_PASSWORD=" + values[4] + "\n")
            for value in values:
                self.assertIsNone(find_secret("x " + value, p.root))

    def test_symlinks_skipped(self) -> None:
        values = [self._pw() for _ in range(2)]
        with TempProject(git=False) as p:
            outside = os.path.join(os.path.dirname(p.root), "outside")
            os.makedirs(outside)
            with open(os.path.join(outside, "secrets"), "w") as f:
                f.write("DB_PASSWORD=" + values[0] + "\n")
            os.symlink(os.path.join(outside, "secrets"), p.path(".env"))
            os.makedirs(p.path("apps"))
            with open(os.path.join(outside, ".env"), "w") as f:
                f.write("DB_PASSWORD=" + values[1] + "\n")
            os.symlink(outside, p.path("apps/linked"))
            for value in values:
                self.assertIsNone(find_secret("x " + value, p.root))

    def test_missing_and_unreadable_handled(self) -> None:
        pw = self._pw()
        self.assertIsNone(find_secret("x " + pw, "/nonexistent/project/root"))
        with TempProject(git=False) as p:
            self.assertIsNone(find_secret("x " + pw, p.root))  # no .env at all
            os.makedirs(p.path(".env"))  # a folder named .env
            self.assertIsNone(find_secret("x " + pw, p.root))
            p.write(".env.bad", b"JUNK=\xff\xfe\nDB_PASSWORD=" + pw.encode() + b"\n")  # invalid UTF-8
            self.assertEqual(find_secret("x " + pw, p.root), "value from .env")

    def test_change_to_env_file_is_seen(self) -> None:
        first, second = self._pw(), self._pw() + "Z9"
        with TempProject(git=False) as p:
            p.write(".env", "DB_PASSWORD=" + first + "\n")
            self.assertEqual(find_secret("x " + first, p.root), "value from .env")
            p.write(".env", "DB_PASSWORD=" + second + "\n")
            self.assertIsNone(find_secret("x " + first, p.root))
            self.assertEqual(find_secret("x " + second, p.root), "value from .env")

    def test_values_never_stored_or_exposed(self) -> None:
        pw = self._pw()
        with TempProject(git=False) as p:
            p.write(".env", "DB_PASSWORD=" + pw + "\n")
            before = _tree(p.root)
            label = find_secret("x " + pw, p.root)
            self.assertEqual(label, "value from .env")
            self.assertFalse(pw in str(label), "label holds the value")
            self.assertEqual(_tree(p.root), before)


class EnvValuesSecondReviewTest(unittest.TestCase):
    """Cases from the second independent review."""

    def setUp(self) -> None:
        self.rng = random.Random(20261214)

    def _pw(self) -> str:
        return "Gh7" + _chars(self.rng, 5)

    def test_ordinary_mixed_values_never_block(self) -> None:
        env = {
            "LANG": "en_US.UTF-8", "JAVA_OPTS": "-Xmx512m", "IMAGE_TAG": "v1.2.3-RC1",
            "PYTHON_VERSION": "Python3.11", "REDIS_IMAGE": "Redis-7.2", "APP_NAME": "MyApp2024",
            "AUTH_HEADER": "X-Api-Key", "AUTH_URL": "http" + "://localhost:8080",
            "AUTH0_DOMAIN": "myapp.eu.auth0.com", "KEY_FILE": "./certs/server.key",
            "GOOGLE_APPLICATION_CREDENTIALS": "/app/gcp-sa.json", "PASSWORD_HASHER": "argon2id",
            "AUTH_PROVIDER": "keycloak-17", "SESSION_TOKEN_COOKIE": "sid_v2",
        }
        with TempProject(git=False) as p:
            p.write(".env", "".join(k + "=" + v + "\n" for k, v in env.items()) + "DB_PASS=root12\n")
            for value in env.values():
                with self.subTest(value=value):
                    self.assertIsNone(find_secret("we use " + value + " here", p.root))
            self.assertIsNone(find_secret("see the root123 folder", p.root))  # glued to a digit
            self.assertEqual(find_secret("see the root12 folder", p.root), "value from .env")

    def test_bom_and_parser_edge_cases(self) -> None:
        v = [self._pw() for _ in range(6)]
        with TempProject(git=False) as p:
            p.write(".env", b"\xef\xbb\xbfDB_PASSWORD=" + v[0].encode() + b"\n")
            p.write(".env.a", "TITLE='it\nAPI_TOKEN=" + v[1] + "\n")  # stray quote
            p.write(".env.b", 'JWT_SECRET="ab\\"' + v[2] + '"\n')  # escaped quote
            p.write(".env.c", "DB_PASSWORD=`" + v[3] + "`\n")
            p.write(".env.d", "export\tSESSION_SECRET=" + v[4] + "\n")
            p.write(".env.e", 'APP_SECRET="' + v[5] + '\\$"\n')  # escaped dollar
            for i, value in enumerate([v[0], v[1], 'ab"' + v[2], v[3], v[4], v[5] + "$"]):
                with self.subTest(index=i):
                    self.assertEqual(find_secret("x " + value + " y", p.root), "value from .env")

    def test_stray_quote_is_not_slow(self) -> None:
        with TempProject(git=False) as p:
            p.write(".env", "TITLE='it\n" + "LINE=word\n" * 90000)
            start = time.perf_counter()
            find_secret("x", p.root)
            self.assertLess(time.perf_counter() - start, 1.0)

    def test_values_with_spaces_and_url_passwords(self) -> None:
        app_pw = " ".join(_chars(self.rng, 4, string.ascii_lowercase) for _ in range(4))
        token = "Ab3xY7qZ"
        url_pw = self._pw()
        with TempProject(git=False) as p:
            p.write(".env", "\n".join([
                'SMTP_PASSWORD="' + app_pw + '"',
                'AUTH_HEADER="Bea' + 'rer ' + token + '"',
                "DATABASE_URL=postgres" + "://app:" + url_pw + "@db.internal/app",
                ""]))
            self.assertEqual(find_secret("mail uses " + app_pw, p.root), "value from .env")
            self.assertIsNone(find_secret("use " + token))
            self.assertEqual(find_secret("use " + token, p.root), "value from .env")
            self.assertEqual(find_secret("staging uses " + url_pw, p.root), "value from .env")

    def test_cache_sees_same_size_edit_and_new_permission(self) -> None:
        first = self._pw()
        second = first[:-1] + ("A" if first[-1] != "A" else "B")
        with TempProject(git=False) as p:
            path = p.write(".env", "DB_PASSWORD=" + first + "\n")
            st = os.stat(path)
            self.assertEqual(find_secret("x " + first, p.root), "value from .env")
            p.write(".env", "DB_PASSWORD=" + second + "\n")
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))  # same size, same mtime
            self.assertEqual(find_secret("x " + second, p.root), "value from .env")
            os.chmod(path, 0)
            try:
                if not os.access(path, os.R_OK):  # root can still read it
                    self.assertEqual(find_secret("x " + second, p.root), "secret check failed")
                os.chmod(path, 0o600)
                self.assertEqual(find_secret("x " + second, p.root), "value from .env")
            finally:
                os.chmod(path, 0o600)

    def test_walk_finds_nested_files_and_respects_limits(self) -> None:
        v = [self._pw() for _ in range(4)]
        with TempProject(git=False) as p:
            for i in range(30):
                for j in range(30):
                    os.makedirs(p.path("pkg%02d/sub%02d" % (i, j)))
            p.write("apps/web/.env", "DB_PASSWORD=" + v[0] + "\n")
            p.write("a/b/c/.env", "DB_PASSWORD=" + v[1] + "\n")  # too deep
            p.write("vendor/x/.env", "DB_PASSWORD=" + v[2] + "\n")
            p.write("dist/.env", "DB_PASSWORD=" + v[3] + "\n")
            self.assertEqual(find_secret("x " + v[0], p.root), "value from .env")
            for value in v[1:]:
                self.assertIsNone(find_secret("x " + value, p.root))

    def test_fifo_named_env_is_skipped(self) -> None:
        pw = self._pw()
        with TempProject(git=False) as p:
            os.mkfifo(p.path(".env"))
            p.write(".env.local", "DB_PASSWORD=" + pw + "\n")
            self.assertEqual(find_secret("x " + pw, p.root), "value from .env")

    def test_nothing_printed_or_logged(self) -> None:
        import contextlib
        import io
        import logging
        pw = self._pw()
        out, err = io.StringIO(), io.StringIO()
        with TempProject(git=False) as p, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            p.write(".env", "DB_PASSWORD=" + pw + "\n")
            with self.assertNoLogs(level=logging.DEBUG) if hasattr(self, "assertNoLogs") else contextlib.nullcontext():
                find_secret("x " + pw, p.root)
                find_secret("nothing here", p.root)
        self.assertEqual(out.getvalue() + err.getvalue(), "")

    def test_non_string_text_fails_closed(self) -> None:
        pw = self._pw()
        with TempProject(git=False) as p:
            p.write(".env", "DB_PASSWORD=" + pw + "\n")
            self.assertEqual(find_secret(pw.encode(), p.root), "secret check failed")  # type: ignore[arg-type]
            self.assertEqual(find_secret(None), "secret check failed")  # type: ignore[arg-type]


def _seeded_pw(rng: random.Random) -> str:
    return "Gh7" + _chars(rng, 9)


class OneWordNamesTest(unittest.TestCase):
    """Secret words inside a name written as one word (PGPASSWORD, DBPASS)."""

    def test_one_word_names_caught(self) -> None:
        rng = random.Random(20261215)
        for name in ("PGPASSWORD", "DBPASS", "SECRETKEY", "AUTHTOKEN", "dbpassword", "SMTPPASS", "MYSQLPWD",
                     "clientsecret", "ACCESSTOKEN", "REFRESH_ACCESSTOKEN", "APISECRETKEY", "SIGNINGKEY",
                     "ldapPassphrase", "GH_AUTHTOKEN", "x-authtoken", "REDISPASSWD"):
            pw = _seeded_pw(rng)
            with self.subTest(name=name):
                self.assertEqual(find_secret(name + "=" + pw), "secret assignment")
                self.assertEqual(find_secret("export " + name + "='" + pw + "'"), "secret assignment")

    def test_programming_names_with_values_pass(self) -> None:
        for text in (
            "TOKENIZER=bert-base-uncased", "tokenizer: AutoTokenizer", "TOKENIZER_PATH=./models/v2",
            "secretary: Jane-Doe", "SECRETARIAT_URL=intranet-v2", "BYPASS_CACHE=on-demand",
            "BYPASS=read-only", "COMPASS_HEADING=north-east", "monkey_patch: enabled-v2", "MONKEY=Patch-2",
            "TURKEY=Ankara-06", "hockey_team: Red-Wings", "whiskey: Jack-Daniels", "author: Jane_Doe",
            "AUTHOR_ID=user-42", "keyboard: US-intl", "passthrough: read-only", "passenger_count: 2-4",
            "max_tokens: 4096", "tokens_used: 1.2k", "PASS_THRESHOLD=0.95", "PASS_RATE=95%",
            "PASSWORD_MIN_LENGTH=12", "keyspace: users-v2", "tokenize_fn: str.split", "TOKENS_PER_MINUTE=90000",
            "PASSPORT_NUMBER_FIELD=passport-no",
            # Exceptions also inside camelCase and one-word names (third review).
            "cacheBypass=read-only", "proxyBypass=localhost,127.0.0.1", "digitalCompass: north-east",
            "CACHEBYPASS=auto", "sessionTokenHandler=cache-row3", "accessTokenExpiry=30-minutes",
        ):
            with self.subTest(text=text):
                self.assertIsNone(find_secret(text))

    def test_generated_names_with_values_pass(self) -> None:
        names = _identifiers(500)
        rng = random.Random(7)
        flagged = []
        for name in names:
            value = rng.choice(_WORDS) + "-" + rng.choice(_WORDS) + str(rng.randint(1, 9))
            if find_secret(name + "=" + value) is not None:
                flagged.append(name)
        # Names holding a secret word (userToken, tokenRowPage) may count; no other name may.
        self.assertEqual([n for n in flagged if not _has_secret_word(n)], [])

    def test_camel_case_secret_words_anywhere(self) -> None:
        rng = random.Random(20261216)
        for name in ("secretKeyBase", "dbPasswordProd", "apiKeyV2", "apiKey2", "passwordPlain",
                     "githubTokenRo", "clientSecretValue"):
            with self.subTest(name=name):
                self.assertEqual(find_secret(name + "=" + _seeded_pw(rng)), "secret assignment")


def _has_secret_word(name: str) -> bool:
    import re
    return bool(re.search(r"(?i)token|secret|key|pass|pwd|auth|credential", name))


class ShortPasswordsTest(unittest.TestCase):
    def test_short_passwords_caught(self) -> None:
        cases = [
            ("DB_PASSWORD=" + "ab" + "12", "secret assignment"),
            ("PGPASSWORD=" + "hun" + "ter", "secret assignment"),
            ("DBPASS=" + "kit" + "t3n", "secret assignment"),
            ("DB_PASSWORD: " + "hun" + "ter", "secret assignment"),
            ("POSTGRES_PASSWORD: " + "kit" + "ten", "secret assignment"),
            ("PASSWORD = " + "kit" + "ten", "secret assignment"),
            ('{"password": ' + "123" + "456" + "}", "secret assignment"),
            ("password: " + "1234" + "5678", "secret assignment"),
            ("dbPassword=" + "kit" + "ten", "secret assignment"),
            ('{"password": "' + "kit" + "ten" + '"}', "secret assignment"),
            ("password: '" + "ab" + "cd" + "'", "secret assignment"),
            ("SMTP_PASS=" + "Zx" + "9!", "secret assignment"),
            ("ADMIN_PWD=" + "12" + "34", "secret assignment"),
            ("the password is " + "ab" + "c1", "credential value"),
            ("passphrase: " + "x9" + "!z", "secret assignment"),
            ("passphrase -> " + "x9" + "!z", "credential value"),
        ]
        for text, label in cases:
            with self.subTest(label=label, text_length=len(text)):
                self.assertEqual(find_secret(text), label)

    def test_password_words_that_are_not_passwords(self) -> None:
        for text in (
            "password: required", "password: rotated monthly", "PASSWORD: optional", "DB_PASSWORD=",
            "DB_PASSWORD=true", "PASSWORD=none", "password: ask Jane", "DB_PASSWORD=$DB_PASSWORD",
            "password is required", "the password is stored in the vault", "password: see 1Password",
            "DB_PASSWORD=<set me>", "password: null", "PASSWORD=***", "password: hidden",
            "DB_PASSWORD=${DB_PASSWORD}", "password: str", "password: string",
            "password: bool", "password -> redacted", "PGPASSWORD=", "passwords: 3",
            # Third review: test passes, render passes, code, title-case prose, the shell's PWD.
            "TEST_PASS=done", "PASS=fail", "Tests pass: 12/12", "pass: 100%", "Note on first pass: v2.0 only",
            "renderPass=main", "RENDERPASS=bloom", "multipass=auto", "FIRSTPASS=done",
            "User(email=email, password=hashed)", "create_user(password=plain)",
            "Password: Never commit it", "Reset password: Admin panel only", "PWD=/app", "OLDPWD=~/src",
        ):
            with self.subTest(text=text):
                self.assertIsNone(find_secret(text))


class FailClosedTest(unittest.TestCase):
    """If the check cannot finish, nothing is saved: a label, never None."""

    def test_internal_error_fails_closed(self) -> None:
        from unittest import mock

        from project_memory import secretgate
        with mock.patch.object(secretgate, "_high_entropy", side_effect=RuntimeError("boom")):
            self.assertEqual(find_secret("x " + "a" * 30), "secret check failed")
        with TempProject(git=False) as p:
            p.write(".env", "DB_PASSWORD=" + _seeded_pw(random.Random(1)) + "\n")
            with mock.patch.object(secretgate, "_parse_env_lines", side_effect=RuntimeError("boom")):
                self.assertEqual(find_secret("nothing here", p.root), "secret check failed")
            with mock.patch.object(secretgate, "_walk", side_effect=RuntimeError("boom")):
                secretgate._ENV_WALK.clear()
                self.assertEqual(find_secret("nothing here", p.root), "secret check failed")

    def test_unreadable_env_fails_closed(self) -> None:
        with TempProject(git=False) as p:
            path = p.write(".env.local", "DB_PASSWORD=" + _seeded_pw(random.Random(2)) + "\n")
            os.chmod(path, 0)
            try:
                if os.access(path, os.R_OK):
                    self.skipTest("running as a user who can read anything")
                self.assertEqual(find_secret("nothing here", p.root), "secret check failed")
            finally:
                os.chmod(path, 0o600)
            self.assertIsNone(find_secret("nothing here", p.root))

    def test_oversized_env_fails_closed(self) -> None:
        with TempProject(git=False) as p:
            p.write(".env", "A=b\n" + "#" * (1024 * 1024 + 1))
            self.assertEqual(find_secret("nothing here", p.root), "secret check failed")

    def test_missing_env_is_fine(self) -> None:
        pw = _seeded_pw(random.Random(3))
        self.assertIsNone(find_secret("x " + pw, "/nonexistent/project/root"))
        with TempProject(git=False) as p:
            self.assertIsNone(find_secret("x " + pw, p.root))
            os.makedirs(p.path(".env"))  # a folder named .env
            self.assertIsNone(find_secret("x " + pw, p.root))
            os.rmdir(p.path(".env"))
            p.write(".env", "DB_PASSWORD=" + pw + "\n")
            self.assertEqual(find_secret("x " + pw, p.root), "value from .env")
            os.remove(p.path(".env"))  # deleted after it was seen
            self.assertIsNone(find_secret("x " + pw, p.root))


class EnvThirdReviewTest(unittest.TestCase):
    def test_unclosed_quote_and_spanned_lines(self) -> None:
        rng = random.Random(20261217)
        a, b = _seeded_pw(rng), _seeded_pw(rng)
        with TempProject(git=False) as p:
            p.write(".env", 'DB_PASSWORD="' + a + "\n")
            p.write(".env.local", 'NOTE="first line\nAPI_TOKEN=' + b + '\nlast"\n')
            self.assertEqual(find_secret("x " + a, p.root), "value from .env")
            self.assertEqual(find_secret("x " + b, p.root), "value from .env")

    def test_dotted_password_kept(self) -> None:
        value = "hunt" + "er2.0"
        with TempProject(git=False) as p:
            p.write(".env", "DB_PASSWORD=" + value + "\nAPI_HOST=api.internal.example\n")
            self.assertEqual(find_secret("use " + value + " here", p.root), "value from .env")
            self.assertIsNone(find_secret("call api.internal.example", p.root))

    def test_unreadable_folder_skipped_and_seen_again(self) -> None:
        pw = _seeded_pw(random.Random(6))
        with TempProject(git=False) as p:
            p.write("apps/.env", "DB_PASSWORD=" + pw + "\n")
            os.chmod(p.path("apps"), 0)
            try:
                if os.access(p.path("apps"), os.R_OK):
                    self.skipTest("running as a user who can read anything")
                self.assertIsNone(find_secret("x " + pw, p.root))  # skipped, as documented
            finally:
                os.chmod(p.path("apps"), 0o755)
            self.assertEqual(find_secret("x " + pw, p.root), "value from .env")

    def test_other_folder_errors_fail_closed(self) -> None:
        import errno
        from unittest import mock

        from project_memory import secretgate
        with TempProject(git=False) as p:
            p.write(".env", "A=b\n")
            secretgate._ENV_WALK.clear()
            with mock.patch.object(secretgate.os, "scandir", side_effect=OSError(errno.EIO, "io")):
                self.assertEqual(find_secret("nothing", p.root), "secret check failed")

    def test_overlong_line_fails_closed(self) -> None:
        with TempProject(git=False) as p:
            p.write(".env", "DB_PASSWORD=x #" + "-" * (70 * 1024) + "\n")
            self.assertEqual(find_secret("nothing", p.root), "secret check failed")

    def test_crowded_folder_still_checks_common_names(self) -> None:
        from unittest import mock

        from project_memory import secretgate
        pw = _seeded_pw(random.Random(7))
        with TempProject(git=False) as p:
            for i in range(30):
                p.write("f%02d.txt" % i, "x")
            p.write(".env", "DB_PASSWORD=" + pw + "\n")
            p.write(".env.local", "DB_PASSWORD=" + pw + "Z\n")
            secretgate._ENV_WALK.clear()
            with mock.patch.object(secretgate, "_ENV_MAX_ENTRIES", 5):
                self.assertEqual(find_secret("x " + pw, p.root), "value from .env")
                self.assertEqual(find_secret("x " + pw + "Z", p.root), "value from .env")


class EnvMemoryTest(unittest.TestCase):
    """Only the secret values are kept; no file contents stay in memory."""

    def test_only_secret_values_kept(self) -> None:
        from project_memory import secretgate
        pw = _seeded_pw(random.Random(4))
        with TempProject(git=False) as p:
            p.write(".env", "NODE_ENV=production\nAPP_TITLE=checkout-portal\nDB_PASSWORD=" + pw + "\n")
            self.assertEqual(find_secret("x " + pw, p.root), "value from .env")
            kept = repr(secretgate._ENV_CACHE) + repr(secretgate._ENV_WALK) + repr(secretgate._ENV_VALUES)
            for word in ("NODE_ENV", "production", "checkout-portal", "DB_PASSWORD"):
                self.assertFalse(word in kept, "file contents kept in memory")  # assertNotIn would print them
            self.assertFalse(any(isinstance(x, bytes) for x in _flatten(secretgate._ENV_CACHE)))

    def test_removed_files_forgotten(self) -> None:
        import re

        from project_memory import secretgate
        pw = _seeded_pw(random.Random(5))
        with TempProject(git=False) as p:
            p.write("apps/web/.env", "DB_PASSWORD=" + pw + "\n")
            self.assertEqual(find_secret("x " + pw, p.root), "value from .env")
            os.remove(p.path("apps/web/.env"))
            self.assertIsNone(find_secret("x " + pw, p.root))
            self.assertFalse(pw in repr(secretgate._ENV_VALUES), "a removed file's value is still kept")
            self.assertFalse(any(pw in repr(k) for k in getattr(re, "_cache", {})), "value left in re's cache")

    def test_short_env_passwords_found(self) -> None:
        short = "Zx" + "9q"
        with TempProject(git=False) as p:
            p.write(".env", "DBPASS=" + short + "\nDB_HOST=postgres\n")
            self.assertEqual(find_secret("use " + short, p.root), "value from .env")
            self.assertIsNone(find_secret("the db is postgres", p.root))  # a host name, not a password
            # A common word is still a real password when a password name holds it.
            p.write(".env", "DB_HOST=db.internal\nDB_PASSWORD=postgres\nADMIN_PWD=admin\n")
            self.assertEqual(find_secret("the db is postgres", p.root), "value from .env")
            self.assertEqual(find_secret("log in as admin", p.root), "value from .env")
            self.assertIsNone(find_secret("the postgresql docs", p.root))  # a longer word


def _flatten(obj: object) -> list:
    out: list = []
    stack = [obj]
    while stack:
        x = stack.pop()
        out.append(x)
        if isinstance(x, dict):
            stack.extend(x.keys())
            stack.extend(x.values())
        elif isinstance(x, (list, tuple, set, frozenset)):
            stack.extend(x)
    return out


if __name__ == "__main__":
    unittest.main()
