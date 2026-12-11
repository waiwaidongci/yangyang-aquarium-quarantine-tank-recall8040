"""Small JSON HTTP API, intended for private deployment or local operation."""
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
from urllib.parse import parse_qs, unquote, urlsplit

from .codec import MAX_BODY, decode, encode
from .domain import aquarium_count, bulletin
from .errors import ServiceError

LOGGER = logging.getLogger(__name__)


class ApiServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, address, app):
        self.app = app
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, message, *args):
        LOGGER.info(message, *args)

    def log_request(self, code="-", size="-"):
        # Do not log query strings or bodies that may contain search terms.
        LOGGER.info("%s %s %s", self.command, urlsplit(self.path).path, code)

    def write_json(self, code, value):
        raw = encode(value).encode("utf-8")
        self.send_response(code, HTTPStatus(code).phrase)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def handle_route(self, route):
        try:
            status, result = route()
        except ServiceError as exc:
            status, result = exc.status, exc.response()
        except TimeoutError:
            status, result = 408, ServiceError(408, "timeout", "Timed out reading request").response()
        except Exception:
            LOGGER.exception("Unhandled request")
            status = 500
            result = ServiceError(500, "internal_error", "Unexpected service failure").response()
        try:
            self.write_json(status, result)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        self.handle_route(self.get_route)

    def do_POST(self):
        self.handle_route(self.post_route)

    def get_route(self):
        app = self.server.app
        target = urlsplit(self.path)
        if target.path == "/health":
            if not app.storage.ready():
                raise ServiceError(503, "not_ready", "Database did not respond")
            return 200, {"status": "ok", "journal": "wal"}
        if target.path == "/v1/actions":
            return 200, {"actions": sorted(app.actions)}
        if target.path.startswith(("/v1/bulletins", "/v1/bulletin/", "/v1/announcements",
                                   "/v1/announcement/", "/v1/notices", "/v1/notice/",
                                   "/v1/periods/", "/v1/issues/", "/v1/public/bulletins/",
                                   "/v1/public/announcements/")):
            return self.bulletin_route(target)
        if target.path.startswith(("/v1/count-sessions", "/v1/count-baselines",
                                   "/v1/tank-counts", "/v1/tank-count-baselines")):
            return self.count_route(target)
        if target.path == "/v1/audit":
            try:
                values = parse_qs(target.query, max_num_fields=4, keep_blank_values=True)
                if set(values) - {"limit"} or len(values.get("limit", [])) > 1:
                    raise ValueError("unexpected query")
                limit = int(values.get("limit", ["25"])[0])
                if not 1 <= limit <= 100:
                    raise ValueError("out of range")
            except ValueError as exc:
                raise ServiceError(400, "invalid_limit", "Use one limit between 1 and 100") from exc
            return 200, {"events": app.recent_actions(limit)}
        raise ServiceError(404, "not_found", "Unknown endpoint")

    @staticmethod
    def single_query(target, allowed):
        try:
            values = parse_qs(target.query, max_num_fields=8, keep_blank_values=True)
            if set(values) - set(allowed) or any(len(items) != 1 for items in values.values()):
                raise ValueError("unexpected query parameter")
            return {key: items[0] for key, items in values.items()}
        except ValueError as exc:
            if isinstance(exc, ServiceError):
                raise
            raise ServiceError(400, "invalid_query", "Check the query parameters") from exc

    @staticmethod
    def boolean_query(value):
        if value is None:
            return None
        if value.lower() in {"1", "true", "yes", "on"}:
            return True
        if value.lower() in {"0", "false", "no", "off"}:
            return False
        raise ValueError("boolean query parameter")

    def bulletin_route(self, target):
        path = target.path
        prefixes = ("/v1/bulletin/", "/v1/announcement/", "/v1/announcements/",
                    "/v1/notice/", "/v1/notices/", "/v1/periods/", "/v1/issues/",
                    "/v1/public/bulletins/", "/v1/public/announcements/")
        for prefix in prefixes:
            if path.startswith(prefix):
                path = "/v1/bulletins/" + path[len(prefix):]
                break
        parts = [unquote(part) for part in path.split("/") if part]
        if len(parts) < 2 or parts[0] != "v1" or parts[1] != "bulletins":
            raise ServiceError(404, "not_found", "Unknown bulletin endpoint")
        params = self.single_query(target, {"edition", "print_id", "supplement", "limit"})
        with self.server.app.storage.connection() as db:
            try:
                if len(parts) == 2:
                    limit = int(params.get("limit", "25"))
                    if not 1 <= limit <= 100:
                        raise ValueError("limit out of range")
                    return 200, bulletin.list_issues(db, {"limit": limit})
                issue_id = parts[2]
                data = {"issue_id": issue_id}
                if "edition" in params:
                    data["edition"] = int(params["edition"])
                if "print_id" in params:
                    data["print_id"] = params["print_id"]
                if "supplement" in params:
                    data["supplement"] = self.boolean_query(params["supplement"])
                segment = parts[3] if len(parts) > 3 else "announcement"
                if segment in {"announcement", "notice"}:
                    return 200, bulletin.query_announcement(db, data)
                if segment in {"convention", "conventions"}:
                    return 200, bulletin.get_convention(db, data)
                if segment == "supplement":
                    data["supplement"] = True
                    if len(parts) == 5 and parts[4] in {"convention", "conventions"}:
                        return 200, bulletin.get_convention(db, data)
                    return 200, bulletin.query_announcement(db, data)
                if segment == "prints":
                    rows = db.execute(
                        "SELECT print_id,edition,kind,request_digest,created_at FROM bulletin_prints "
                        "WHERE issue_id=? ORDER BY edition", (issue_id,),
                    ).fetchall()
                    return 200, {"issue_id": issue_id, "prints": [dict(row) for row in rows]}
            except ValueError as exc:
                raise ServiceError(422, "invalid_bulletin_request", str(exc)) from exc
        raise ServiceError(404, "not_found", "Unknown bulletin endpoint")

    def count_route(self, target):
        parts = [unquote(part) for part in target.path.split("/") if part]
        if len(parts) < 2 or parts[0] != "v1" or parts[1] not in {
                "count-sessions", "count-baselines", "tank-counts", "tank-count-baselines"}:
            raise ServiceError(404, "not_found", "Unknown count endpoint")
        params = self.single_query(target, {"limit"})
        with self.server.app.storage.connection() as db:
            try:
                if len(parts) == 2:
                    limit = int(params.get("limit", "25"))
                    if not 1 <= limit <= 100:
                        raise ValueError("limit out of range")
                    return 200, aquarium_count.list_sessions(db, {"limit": limit})
                return 200, aquarium_count.get_baseline(db, {"session_id": parts[2]})
            except ValueError as exc:
                raise ServiceError(422, "invalid_count_request", str(exc)) from exc

    def post_route(self):
        target = urlsplit(self.path)
        parts = target.path.split("/")
        if len(parts) != 4 or parts[1:3] != ["v1", "actions"] or not parts[3] or target.query:
            raise ServiceError(404, "not_found", "Unknown endpoint")
        if self.headers.get_content_type() != "application/json":
            raise ServiceError(415, "unsupported_media_type", "Use application/json")
        if self.headers.get("Transfer-Encoding"):
            raise ServiceError(400, "invalid_framing", "Use a fixed Content-Length")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
            raise ServiceError(400, "invalid_length", "Supply one nonnegative Content-Length")
        if len(lengths[0]) > 8 or int(lengths[0]) > MAX_BODY:
            raise ServiceError(413, "payload_too_large", "JSON input exceeds 256 KiB")
        length = int(lengths[0])
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ServiceError(400, "incomplete_body", "Body did not match Content-Length")
        identifiers = self.headers.get_all("Idempotency-Key", [])
        if len(identifiers) > 1:
            raise ServiceError(400, "invalid_request_id", "Provide one Idempotency-Key")
        result, replayed = self.server.app.dispatch(
            unquote(parts[3]), decode(raw), identifiers[0] if identifiers else None,
        )
        return 200, {"result": result, "replayed": replayed}


def serve(app, host, port):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    with ApiServer((host, port), app) as server:
        LOGGER.info("Listening on %s:%s", *server.server_address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            LOGGER.info("Server stopped")
