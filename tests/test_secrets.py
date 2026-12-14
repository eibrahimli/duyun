"""T02: the secret guard in nsit.secrets.

Every fake secret is assembled here at run time, so no file in the repo matches ./check.
"""
from __future__ import annotations

import os
import random
import string
import time
import unittest
from pathlib import Path
from unittest import mock

from support import ProjectCase

from nsit import secrets

RND = random.Random(2)


def rand(alphabet: str, n: int) -> str:
    return "".join(RND.choice(alphabet) for _ in range(n))


B62 = string.ascii_letters + string.digits
HEX = "0123456789abcdef"


class SecretCase(ProjectCase):
    def assertSecret(self, text: str, value: str | None = None, reason: str | None = None) -> None:
        v = secrets.check([text], self.project)
        self.assertEqual(v.status, "secret", text)
        self.assertTrue(v.reasons)
        for r in v.reasons:
            if value:
                self.assertNotIn(value, r)
        if reason is not None:
            self.assertIn(reason, v.reasons)

    def assertClean(self, text: str) -> None:
        v = secrets.check([text], self.project)
        self.assertEqual(v, secrets.Verdict("clean", []), text)

    def write_env(self, rel: str, data: bytes) -> Path:
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class AcceptanceTest(SecretCase):
    """The task's acceptance criteria, one by one."""

    def test_refused(self) -> None:
        self.assertSecret("password: " + "letmein", "letmein", "password value")
        self.assertSecret("the staging password is " + "hunter" + "2", "hunter2", "password value")
        self.assertSecret("PIN " + "4821", "4821", "PIN value")
        self.assertSecret("passcode: " + "0000", "0000", "passcode value")

    def test_jwt(self) -> None:
        jwt = "eyJ" + rand(B62, 20) + ".eyJ" + rand(B62, 40) + "." + rand(B62, 43)
        self.assertSecret("auth header was " + jwt, jwt, "JWT")

    def test_url_with_credentials(self) -> None:
        url = "postgres://deploy:" + "s3cr" + "etvalue" + "@db.example.invalid/app"
        self.assertSecret("connect with " + url, "s3cretvalue", "URL with a password")

    def test_env_values(self) -> None:
        self.write_env(".env", b"DB_PIN=" + b"4821\nAPI_TOKEN=orangejuice\n")
        self.assertSecret("the code is 4821 today", "4821", ".env key DB_PIN")
        self.assertSecret("I like orangejuice", "orangejuice", ".env key API_TOKEN")

    def test_allowed(self) -> None:
        self.write_env(".env", b"PORT=3000\n")
        self.assertClean("password is required")
        self.assertClean("token limit 4096")
        self.assertClean("port 3000")
        self.assertClean("request 123e4567-e89b-12d3-a456-426614174000 failed")

    def test_commit_ids_pass(self) -> None:
        for sha256 in (False, True):
            with self.subTest(sha256=sha256):
                root = self.init_repo(self.tmp / ("r256" if sha256 else "r1"), sha256=sha256)
                head = self.git("rev-parse", "HEAD", cwd=root).strip()
                self.assertEqual(len(head), 64 if sha256 else 40)
                v = secrets.check(["fixed in " + head + " last week"], root)
                self.assertEqual(v.status, "clean")

    def test_hex_not_in_repo_is_secret(self) -> None:
        self.init_repo()
        value = rand(HEX, 40)
        self.assertSecret("use " + value, value, "long hex string")
        value = rand(HEX, 32)
        self.assertSecret("use " + value, value, "long hex string")

    def test_symlinked_env_never_read(self) -> None:
        outside = self.tmp / "outside.env"
        outside.write_bytes(b"API_TOKEN=orangejuice\n")
        (self.project / ".env").symlink_to(outside)
        sub = self.tmp / "linked"
        sub.mkdir()
        (sub / ".env").write_bytes(b"API_TOKEN=applejuice\n")
        (self.project / "conf").symlink_to(sub)
        with mock.patch.object(secrets.env, "read_nofollow", wraps=secrets.env.read_nofollow) as rd:
            self.assertClean("orangejuice and applejuice")
        self.assertEqual(rd.call_count, 0)

    def test_invalid_utf8_env(self) -> None:
        self.write_env(".env", b"BROKEN=\xff\xfe\x80abcdefghijkl\nAPI_TOKEN=orangejuice\nX_SECRET=ab\xffcd\n")
        self.assertSecret("orangejuice", "orangejuice", ".env key API_TOKEN")
        self.assertSecret("ab�cd", None, ".env key X_SECRET")
        self.assertClean("nothing here")

    def test_forced_error_is_failed(self) -> None:
        with mock.patch.object(secrets, "_env_values", side_effect=RuntimeError("boom")):
            v = secrets.check(["hello"], self.project)
        self.assertEqual(v.status, "failed")
        self.assertNotIn("boom", " ".join(v.reasons))
        with mock.patch.object(secrets, "_scan_text", side_effect=ValueError("x")):
            self.assertEqual(secrets.check(["hello"], self.project).status, "failed")
        self.assertEqual(secrets.check([None], self.project).status, "failed")  # type: ignore[list-item]
        self.assertEqual(secrets.check(["x"], self.tmp / "missing").status, "failed")


class KnownFormatTest(SecretCase):
    def test_check_patterns(self) -> None:
        cases = {
            "sk-" + "ant-" + rand(B62, 30): "Anthropic or OpenAI API key",
            "sk-" + rand(B62, 40): "Anthropic or OpenAI API key",
            "gh" + "p_" + rand(B62, 36): "GitHub token",
            "github" + "_pat_" + rand(B62, 40): "GitHub token",
            "np" + "m_" + rand(B62, 36): "npm token",
            "AK" + "IA" + rand(string.ascii_uppercase + string.digits, 16): "AWS access key ID",
            "xo" + "xb-" + rand(B62, 24): "Slack token",
            "-----BEGIN RSA " + "PRIVATE KEY-----": "private key block",
            "Authorization: " + "Bea" + "rer " + rand(B62, 32): "bearer token",
        }
        for value, reason in cases.items():
            with self.subTest(reason=reason):
                self.assertSecret("x " + value + " y", value, reason)

    def test_find_positions(self) -> None:
        value = "gh" + "p_" + rand(B62, 36)
        text = "token at " + value + "."
        hits = secrets.find(text, self.project)
        self.assertEqual(len(hits), 1)
        self.assertEqual(text[hits[0].start:hits[0].end], value)
        self.assertEqual(hits[0].reason, "GitHub token")

    def test_no_prefix_inside_words(self) -> None:
        self.assertClean("risk-" + "assessment-framework-module-name")
        self.assertClean("Bearer authentication is used by the gateway")


class KeywordTest(SecretCase):
    def test_compound_and_quoted(self) -> None:
        self.assertSecret("DB_PASSWORD=" + "x9", "x9", "password value")
        self.assertSecret("dbPassword: " + "letmein", "letmein", "password value")
        self.assertSecret('{"password": "' + "letmein" + '"}', "letmein", "password value")
        self.assertSecret("api key: " + "abc", "abc", "API key value")
        self.assertSecret("the secret was 'hunter'", "hunter", "secret value")
        self.assertSecret("the token is HunTer", "HunTer", "token value")
        self.assertSecret("password `hunter2`", "hunter2", "password value")

    def test_placeholders_and_words(self) -> None:
        for text in (
            "password: ***", "password: [redacted]", "password: <your password>",
            "API_KEY=${API_KEY}", "token: $NPM_TOKEN", "secret: ${{ secrets.NPM_TOKEN }}",
            "token = os.environ['TOKEN']", "token: process.env.TOKEN",
            "password: see 1Password", "the token from vault", "secret in the vault",
            "password stored in the keychain", "credentials: none", "secret:",
            "password: str", "resetToken: string", "password = \"\"",
            "credentials: ~/.aws/credentials", "PIN: n/a",
            "postgres:" + "//app:${DB_PASS}@db/app", "postgres:" + "//app:<password>@db/app",
            "The password is required.", "Token (see docs)",
        ):
            with self.subTest(text=text):
                self.assertClean(text)

    def test_programming_identifiers(self) -> None:
        for text in (
            "password_hash = bcrypt(pw)", "passwordHash: str", "tokenizer = load()",
            "max_tokens: 4096", "MAX_TOKENS = 4096", "pin_memory: true",
            "cd $(pwd) && ls", "run `pwd` first", "pwd && ls", "pwd | tee out",
            "the token `GITHUB_TOKEN` must be set", "use the token refreshToken here",
            "secretKeyRef: name", "PasswordResetForm.tsx", "token-based auth",
            "keep secret files out", "pin react to the major version",
            "getUserAuthenticationTokenFromRequest()",
            "src/components/UserProfileSettingsPanel.tsx",
            "test_large_32b_binunicode8", "PYTHONDONTWRITEBYTECODE=1",
            "base64EncodedSha256DigestValue", "parseHTTPResponseHeadersQuickly",
            "test/xmltestdata/c14n-20/out_inC14N3_c14nPrefix.xml",
            "--no-optional-locks --is-shallow-repository",
        ):
            with self.subTest(text=text):
                self.assertClean(text)

    def test_code_assignments(self) -> None:
        """Found by scanning the Python standard library with find()."""
        for text in (
            "self._pwd = pwd", "password = auth[2]", "token = next(g)",
            "self.token = lexer.get_token()", "cache_token = current_token",
            "password = password + pad", "with self.open(member, pwd=pwd) as src:",
            "credentials = netrc.netrc()", "PlainToken = group(Number, Name)",
            '"""Token constants."""', '"bad toplevel token %r" % tt',
            'print("token: {0}".format(t))', "password: Optional[str] = None",
            '"on systems without the pwd module")', "token = self.config.api_token",
            "SimpleXMLRPCDispatcher", "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
            "if token == 'def':", "ERRORTOKEN = 58", "node_token = current_ast_node.type",
            "IPv6Address(42540766411282592856903984951653826560)",
            "self.password = credentials", "self.passwd = password_mgr",
            "pwd = (self.password.encode('utf-8') if x else y)",
        ):
            with self.subTest(text=text):
                self.assertClean(text)

    def test_code_shape_does_not_hide_values(self) -> None:
        self.assertSecret("password = " + "hunter2", "hunter2", "password value")
        self.assertSecret("password=" + "letmein", "letmein", "password value")
        self.assertSecret("token: '" + "abc.def" + "'", "abc.def", "token value")


class EntropyTest(SecretCase):
    def test_random_tokens(self) -> None:
        for alphabet in (B62, B62 + "+/", B62 + "_-"):
            value = rand(alphabet, 40)
            with self.subTest(value=alphabet[-2:]):
                self.assertSecret("value " + value + " end", value, "high-entropy string")

    def test_secret_with_slashes(self) -> None:
        value = rand(B62, 13) + "/" + rand(B62, 7) + "/" + rand(B62, 18)
        self.assertSecret("aws " + value, value, "high-entropy string")

    def test_short_hex_and_low_entropy_pass(self) -> None:
        self.assertClean("abbrev " + rand(HEX, 12) + " and " + rand(HEX, 30))
        self.assertClean("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"[:31])

    def test_path_with_commit_segment(self) -> None:
        root = self.init_repo()
        head = self.git("rev-parse", "HEAD").strip()
        self.assertEqual(secrets.check(["see blob/" + head + "/README"], root).status, "clean")


class EnvFileTest(SecretCase):
    def test_which_files(self) -> None:
        self.write_env(".env.local", b"A_TOKEN=valueone\n")
        self.write_env("a/b/c/.env", b"B_TOKEN=valuetwo\n")
        self.write_env("a/b/c/d/.env", b"C_TOKEN=valuethree\n")
        self.write_env(".env.example", b"D_TOKEN=valuefour\n")
        self.write_env("node_modules/x/.env", b"E_TOKEN=valuefive\n")
        self.write_env(".git/.env", b"F_TOKEN=valuesix\n")
        self.write_env("venv/.env", b"G_TOKEN=valueseven\n")
        self.write_env("py/pyvenv.cfg", b"home = /usr\n")
        self.write_env("py/.env", b"H_TOKEN=valueeight\n")
        self.assertSecret("valueone", None, ".env key A_TOKEN")
        self.assertSecret("valuetwo", None, ".env key B_TOKEN")
        for word in ("valuethree", "valuefour", "valuefive", "valuesix", "valueseven", "valueeight"):
            with self.subTest(word=word):
                self.assertClean(word)

    def test_which_keys(self) -> None:
        self.write_env(".env", b"\n".join([
            b"# comment",
            b"export SESSION_SECRET='quoted value here'",
            b"STRIPE_KEY=\"keyvalue\"",
            b"DB_PASSWD=pw12 # inline comment",
            b"PING_INTERVAL=9000",
            b"MAPPING_TIMEOUT=5000",
            b"NODE_ENV=production",
            b"BUCKET_NAME=my-app-bucket-name",
            b"MAX_ITEMS=123456789012345",
            b"FEATURE_FLAG=true",
            b"HOMEPAGE=https://example.invalid/some/long/path",
            b"AUTHOR_NAME=a long author name",
            b"PLACEHOLDER_TOKEN=${OTHER}",
        ]) + b"\n")
        self.assertSecret("x quoted value here y", None, ".env key SESSION_SECRET")
        self.assertSecret("keyvalue", None, ".env key STRIPE_KEY")
        self.assertSecret("use pw12 now", None, ".env key DB_PASSWD")
        self.assertSecret("bucket my-app-bucket-name", None, ".env key BUCKET_NAME")
        self.assertSecret("by a long author name", None, ".env key AUTHOR_NAME")
        for text in ("every 9000 ms", "timeout 5000", "production", "123456789012345",
                     "true", "https://example.invalid/some/long/path", "${OTHER}", "pw123"):
            with self.subTest(text=text):
                self.assertClean(text)

    def test_read_fresh_each_time(self) -> None:
        self.assertClean("orangejuice")
        self.write_env(".env", b"API_TOKEN=orangejuice\n")
        self.assertSecret("orangejuice", None, ".env key API_TOKEN")
        os.unlink(str(self.project / ".env"))
        self.assertClean("orangejuice")

    def test_reasons_never_hold_values(self) -> None:
        self.write_env(".env", b"API_TOKEN=orangejuice\n")
        v = secrets.check(["orangejuice", "password: letmein", "PIN 4821"], self.project)
        self.assertEqual(v.status, "secret")
        joined = " ".join(v.reasons)
        for value in ("orangejuice", "letmein", "4821"):
            self.assertNotIn(value, joined)
        self.assertEqual(len(v.reasons), len(set(v.reasons)))


class ReviewFindingsTest(SecretCase):
    """Cases from the T02 review."""

    def test_more_passwords_refused(self) -> None:
        for text, value in (
            ("PGPASSWORD=" + "letmein" + " psql", "letmein"),
            ('password := "' + "hunter2" + '"', "hunter2"),
            ("'password' => '" + "hunter2" + "',", "hunter2"),
            ("PASSWORD=" + "Secret", "Secret"),
            ("password: " + "SuperSecret", "SuperSecret"),
            ("DB_PASSWORD=" + "correct.horse.battery", "correct.horse.battery"),
            ("password: " + "Summer.Time", "Summer.Time"),
            ("password: /" + "x7Hq9!kZ", "x7Hq9!kZ"),
            ("password: <" + "Hx9", "Hx9"),
            ("password: {}" + "hunter2", "hunter2"),
            ("password: ${" + "hunter2", "hunter2"),
            ("password: env(" + "hunter2", "hunter2"),
            ("password: secrets." + "hunter2", "hunter2"),
            ("the staging password is " + "Hunter", "Hunter"),
        ):
            with self.subTest(text=text):
                self.assertSecret(text, value)

    def test_random_tokens_without_mixed_case(self) -> None:
        for alphabet in (string.ascii_lowercase + string.digits, string.ascii_uppercase + string.digits):
            for _ in range(20):
                value = rand(alphabet, 32)
                if secrets._bits(value) < secrets.MIN_BITS:
                    continue
                with self.subTest(value=value):
                    self.assertSecret("x " + value, value, "high-entropy string")

    def test_prefixed_tokens(self) -> None:
        for prefix in ("sk_live_", "glpat-", "hf_"):
            value = prefix + rand(B62, 24)
            with self.subTest(prefix=prefix):
                self.assertSecret("x " + value, value, "high-entropy string")

    def test_url_with_empty_user(self) -> None:
        self.assertSecret("redis:" + "//:" + "Hx9kQ2mZ" + "@cache:6379", "Hx9kQ2mZ", "URL with a password")

    def test_string_instead_of_list_fails(self) -> None:
        self.assertEqual(secrets.check("password: letmein", None).status, "failed")  # type: ignore[arg-type]
        self.assertEqual(secrets.check(b"x", None).status, "failed")  # type: ignore[arg-type]

    @unittest.skipIf(os.geteuid() == 0, "root reads any file")
    def test_unreadable_env_fails(self) -> None:
        path = self.write_env(".env", b"API_TOKEN=orangejuice\n")
        path.chmod(0)
        try:
            self.assertEqual(secrets.check(["orangejuice"], self.project).status, "failed")
        finally:
            path.chmod(0o600)

    def test_oversized_env_fails(self) -> None:
        self.write_env(".env", b"API_TOKEN=orangejuice\n" + b"#" * (secrets.ENV_MAX_READ + 1))
        self.assertEqual(secrets.check(["orangejuice"], self.project).status, "failed")

    @unittest.skipIf(os.geteuid() == 0, "root reads any folder")
    def test_unreadable_subfolder_is_skipped(self) -> None:
        """A database volume owned by another user must not make every check fail."""
        folder = self.project / "data" / "db"
        folder.mkdir(parents=True)
        folder.chmod(0)
        try:
            self.assertClean("hello")
        finally:
            folder.chmod(0o700)

    def test_dependency_pins_and_prose(self) -> None:
        for text in (
            "pin react@18", "pin @types/node to 20.x", "pnpm: pin pnpm@8.15.0",
            "pin: ^18.2.0", 'pin: "18.2.0"', "Never commit the password: use the vault.",
            "password: hashed with bcrypt", "password: min 8", "password: await bcrypt.hash(pw, 10)",
            "const token = req.headers.authorization?.split(' ')[1]",
            "password: '%(db_password)s'", "password: !vault |",
            "password: <your password>", "token: ${{ secrets.NPM_TOKEN }}",
        ):
            with self.subTest(text=text):
                self.assertClean(text)
        self.assertSecret("pin: " + "1234", "1234", "PIN value")

    def test_env_keys_that_are_not_secrets(self) -> None:
        self.write_env(".env", b"\n".join([
            b"AUTH_PROVIDER=github", b"TOKEN_TTL=3600", b"AUTH_URL=http://localhost:3000",
            b"GOOGLE_APPLICATION_CREDENTIALS=./creds/sa.json", b"KEY_PREFIX=myapp",
            b"API_KEY_HEADER=x-api-key", b"DB_PASSWORD_PROD=pw12", b"OTHER_A=abcdefghijk",
            b"OTHER_B=bcdefghijklm", b'PRIVATE_KEY="firstline', b'secondline"',
        ]) + b"\n")
        for text in ("Use github for login", "tokens live 3600 seconds",
                     "open http://localhost:3000 in the browser", "keep ./creds/sa.json out of git",
                     "cache keys start with myapp", "send the x-api-key header", "abcdefghijk"):
            with self.subTest(text=text):
                self.assertClean(text)
        self.assertSecret("use pw12", None, ".env key DB_PASSWORD_PROD")
        self.assertSecret("bcdefghijklm", None, ".env key OTHER_B")
        self.assertSecret("firstline", None, ".env key PRIVATE_KEY")

    def test_skipped_env_names(self) -> None:
        self.write_env(".env.sample", b"A_TOKEN=valueone\n")
        self.write_env(".env.template", b"B_TOKEN=valuetwo\n")
        self.write_env(".venv/.env", b"C_TOKEN=valuethree\n")
        self.assertClean("valueone valuetwo valuethree")

    def test_second_review_false_positives(self) -> None:
        for text in (
            "password = bytes(memoryview(pw))", 'password = getpass.getpass("Password (%s): " % user)',
            'token = base64.b64encode(f"{u}:{p}".encode())', "password = hashlib.sha256(\n  raw).hexdigest()",
            'secret = os.environ.get(\n    "SECRET")', "user, password = HTTPPasswordMgr.find_user_password(self, realm,",
            "## Password Rotation", "See the Password Policy page", "the Passphrase Generator",
            "Enter your Password Below", "Password Hashing Algorithms",
            "%admin ALL=(ALL) NOPASSWD: ALL", "deploy ALL=(ALL) NOPASSWD:ALL",
            "compiled on x86_64-apple-darwin17.0.0", "dk/i18n/charmaps/HP-ROMAN8",
        ):
            with self.subTest(text=text):
                self.assertClean(text)

    def test_second_review_false_negatives(self) -> None:
        for text, value in (
            ("password: " + "Hunter_2.0", "Hunter_2.0"), ("password = " + "Winter_2024.prod", "Winter_2024.prod"),
            ("password: " + "my_pass.2024", "my_pass.2024"), ("token: " + "abc_def.123456", "abc_def.123456"),
            ("Password: <code>" + "hunter2" + "</code>", "hunter2"),
        ):
            with self.subTest(text=text):
                self.assertSecret(text, value)

    def test_pem_header_in_env_is_not_compared(self) -> None:
        self.write_env(".env", b'CERT="-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"\n')
        self.assertClean("a -----BEGIN CERTIFICATE----- header")

    def test_clear_pin_and_password_values(self) -> None:
        for text, value, reason in (
            ("PIN: " + "12", "12", "PIN value"),
            ("pin=" + "7", "7", "PIN value"),
            ("PIN: " + "ab12cd", "ab12cd", "PIN value"),
            ("PIN " + "12", "12", "PIN value"),
            ("password: " + "hunter(2)", "hunter(2)", "password value"),
            ("password = " + "Pass(123)", "Pass(123)", "password value"),
        ):
            with self.subTest(text=text):
                self.assertSecret(text, value, reason)
        for text in (
            "pin react@18", "pin: ^18.2.0", 'pin: "18.2.0"', "pin: v20", "pin: 20.x",
            "pin: >=3.11", "pin: react@18.2", "pin: node/20", "pin react to the major version",
            "token = next(g)", "password = auth[2]", "password = getpass()", "PlainToken = group(Number, Name)",
            "password = bytes(memoryview(pw))", "password: Optional[str] = None", "pwd = pwd",
        ):
            with self.subTest(text=text):
                self.assertClean(text)

    def test_env_combined_key_names(self) -> None:
        self.write_env(".env", b"\n".join([
            b"PGPASSWORD=pg12", b"DBPASS=db34", b"SECRETKEY=sk56", b"MYSQLPWD=my78",
            b"APIKEY=ak90", b"GITHUBTOKEN=gh12", b"AWSCREDENTIALS=aw34",
            b"MONKEY=mk56", b"BYPASS=bp78", b"COMPASS=cp90", b"MAPPING=mp12", b"AUTHOR=au34",
            b"PGPASSFILE=pf56",
        ]) + b"\n")
        for key, value in (("PGPASSWORD", "pg12"), ("DBPASS", "db34"), ("SECRETKEY", "sk56"),
                           ("MYSQLPWD", "my78"), ("APIKEY", "ak90"), ("GITHUBTOKEN", "gh12"),
                           ("AWSCREDENTIALS", "aw34")):
            with self.subTest(key=key):
                self.assertSecret("use " + value + " now", value, ".env key " + key)
        for value in ("mk56", "bp78", "cp90", "mp12", "au34", "pf56"):
            with self.subTest(value=value):
                self.assertClean("use " + value + " now")

    def test_large_inputs_are_fast(self) -> None:
        self.write_env(".env", "".join("K%d_TOKEN=value%dzz\n" % (i, i) for i in range(1000)).encode())
        cases = (
            "a." * 100000, "a-" * 100000, "".join("password: Hx%d!\n" % i for i in range(60000)),
            " ".join(rand(B62, 40) for _ in range(20000)),
            "password ${ " * 20000, "password $( " * 20000, "token: {{ " * 20000, "password: < " * 20000,
            "password = f( " * 20000,
        )
        for text in cases:
            start = time.monotonic()
            verdict = secrets.check([text], self.project)
            self.assertLess(time.monotonic() - start, 3.0, text[:20])
            self.assertNotEqual(verdict.status, "failed", text[:20])


class PasswordOptionTest(SecretCase):
    """T12: a pasted connection command kept its password: `mysql -pPW`, `sshpass -p PW`,
    `redis-cli -a PW` and `curl -u user:PW` passed every detector."""

    def test_passwords_given_as_options(self) -> None:
        pw = "hun" + "ter2zz"
        for text in ("mysql -u root -p%s shop" % pw,
                     "connect with mysql -h db -u root -p'%s' shop" % pw,
                     "mysqldump -uroot -p%s shop > dump.sql" % pw,
                     "mariadb --user=root --password=%s" % pw,
                     "sshpass -p '%s' ssh deploy@10.0.0.5" % pw,
                     "sshpass -p%s scp a b:" % pw,
                     "redis-cli -h cache -a %s ping" % pw,
                     "redis-cli --pass %s" % pw,
                     "curl -u admin:%s https://api.internal/health" % pw,
                     "curl --user admin:%s https://x" % pw,
                     "curl --user=admin:%s https://x" % pw,
                     "wget --password=%s https://x/file" % pw,
                     "wget --http-password %s https://x" % pw,
                     "mongosh -u app -p %s shop" % pw,
                     "docker login -u me -p %s registry.example" % pw,
                     "some-tool --password %s" % pw,
                     "some-tool --pass=%s" % pw,
                     "some-tool --passwd %s" % pw):
            with self.subTest(text=text):
                self.assertSecret(text, pw, "password option")

    def test_long_lines_stay_fast(self) -> None:
        for text in ("curl -x " * 20000, "mysql -h db " * 20000, "sshpass -e " * 20000):
            start = time.monotonic()
            secrets.check([text], self.project)
            self.assertLess(time.monotonic() - start, 2.0, text[:12])

    def test_options_that_hold_no_password(self) -> None:
        for text in ("mysql -u root -p shop",                 # -p alone: mysql asks for it
                     "mysql -u root -P 3306 -h db shop",       # -P is the port
                     "mysql -u root -p$MYSQL_PWD shop",
                     "mysql -u root -p\"${DB_PASSWORD}\" shop",
                     "ssh -p 22 deploy@host",                  # -p is the port for ssh
                     "scp -P 2222 a b:",
                     "sshpass -f ~/.pw ssh host",
                     "sshpass -e ssh host",
                     "redis-cli -a $REDIS_PASSWORD ping",
                     "redis-cli -h cache ping",
                     "curl -u admin https://x",                 # curl asks for it
                     "curl -u \"$USER:$PASS\" https://x",
                     "curl -u admin:<password> https://x",
                     "docker run -u 1000:1000 image",           # uid:gid, and not curl
                     "mkdir -p src/app",
                     "pnpm --filter web --pass-through test",
                     "use --password to give the password",     # prose about the option
                     "wget --password=$(cat ~/.pw) https://x",
                     "docker login -u me --password-stdin registry.example"):
            with self.subTest(text=text):
                self.assertClean(text)


if __name__ == "__main__":
    unittest.main()
