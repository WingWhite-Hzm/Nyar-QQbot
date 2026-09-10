import json
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from nyar_bot.ai.memory_debug import MemoryDebugService, build_memory_debug_service
from nyar_bot.ai.memory_repository import MemoryRepositoryError
from nyar_bot.config import ConfigError, load_ai_config


DEFAULT_MEMORY_WEB_HOST = "127.0.0.1"
DEFAULT_MEMORY_WEB_PORT = 8765


class MemoryWebError(Exception):
    """本地记忆维护 Web 服务异常。"""


@dataclass(frozen=True, slots=True)
class MemoryWebResponse:
    """HTTP 响应对象，方便测试 API 而不必真的启动端口。"""

    status: int
    content_type: str
    body: bytes


class MemoryWebApplication:
    """localhost 维护页面的应用层；HTTP 入口和未来桌面壳都复用这里。"""

    def __init__(self, service: MemoryDebugService):
        self.service = service

    def handle_get(self, path: str, params: dict[str, list[str]]) -> MemoryWebResponse:
        if path == "/":
            return _html_response(_INDEX_HTML)
        if path == "/api/overview":
            return _json_response(asdict(self.service.get_overview()))
        if path == "/api/scopes":
            return _json_response(
                {
                    "scopes": [
                        asdict(summary)
                        for summary in self.service.list_long_term_scopes()
                    ]
                }
            )
        if path == "/api/scope":
            scope_key = _required_text(params, "scope")
            return _json_response(
                {"scope": asdict(self.service.get_long_term_scope(scope_key))}
            )
        if path == "/api/rolling-scopes":
            return _json_response(
                {
                    "scopes": [
                        asdict(summary)
                        for summary in self.service.list_rolling_memory_scopes(
                            _required_text(params, "layer")
                        )
                    ]
                }
            )
        if path == "/api/rolling-scope":
            return _json_response(
                {
                    "scope": asdict(
                        self.service.get_rolling_memory_scope(
                            _required_text(params, "layer"),
                            _required_text(params, "scope"),
                            limit=_int_param(params, "limit", default=100),
                        )
                    )
                }
            )
        if path == "/api/candidates":
            return _json_response(
                {
                    "candidates": [
                        asdict(candidate)
                        for candidate in self.service.list_long_term_candidate_views(
                            status=_status_filter(params, default="pending"),
                            limit=_int_param(params, "limit", default=50),
                            query=_text_param(params, "query"),
                            scope_key=_text_param(params, "scope"),
                        )
                    ]
                }
            )
        if path == "/api/conflicts":
            return _json_response(
                {
                    "conflicts": [
                        asdict(preview)
                        for preview in self.service.preview_candidate_conflicts(
                            status=_status_filter(params, default="pending"),
                            limit=_int_param(params, "limit", default=50),
                        )
                    ]
                }
            )
        if path == "/api/review-preview":
            return _json_response(
                {
                    "decisions": [
                        asdict(decision)
                        for decision in self.service.preview_candidate_review_decisions(
                            status=_status_filter(params, default="pending"),
                            limit=_int_param(params, "limit", default=50),
                        )
                    ]
                }
            )
        if path == "/api/compact-preview":
            scope_key = _required_text(params, "scope")
            return _json_response(
                {"preview": asdict(self.service.preview_long_term_compaction(scope_key))}
            )
        if path == "/api/export":
            snapshot = self.service.export_snapshot(
                include_candidates=_bool_param(params, "include_candidates", True),
                candidate_status=_status_filter(params, default="all"),
                candidate_limit=_int_param(params, "limit", default=0),
                candidate_query=_text_param(params, "query"),
                candidate_scope_key=_text_param(params, "scope"),
            )
            return _json_response({"snapshot": asdict(snapshot)})
        return _json_response({"error": f"未知路径：{path}"}, status=404, ok=False)

    def handle_post(self, path: str, payload: dict[str, Any]) -> MemoryWebResponse:
        if path == "/api/rolling-clear":
            _require_confirm(payload)
            result = self.service.clear_rolling_memory_scope(
                _payload_text(payload, "layer"),
                _payload_text(payload, "scope"),
            )
            return _json_response({"result": asdict(result)})
        if path == "/api/review-apply":
            _require_confirm(payload)
            return _json_response(
                {
                    "result": asdict(
                        self.service.apply_candidate_reviews(
                            limit=_payload_int(payload, "limit", default=20)
                        )
                    )
                }
            )
        if path == "/api/candidate-status":
            _require_confirm(payload)
            new_status = str(payload.get("status", "")).strip()
            if not new_status:
                raise ValueError("缺少候选状态")
            result = self.service.set_candidate_status_by_id(
                candidate_id=str(payload.get("candidate_id", "")).strip(),
                new_status=new_status,
            )
            return _json_response({"result": asdict(result)})
        if path == "/api/candidate-promote":
            _require_confirm(payload)
            result = self.service.promote_candidate_by_id(
                candidate_id=str(payload.get("candidate_id", "")).strip()
            )
            return _json_response({"result": asdict(result)})
        if path == "/api/candidate-resolve":
            _require_confirm(payload)
            result = self.service.resolve_candidate_by_id(
                candidate_id=_payload_text(payload, "candidate_id"),
                target_entry_id=_payload_text(payload, "target_entry_id"),
                replacement_content=str(
                    payload.get("replacement_content", "")
                ).strip(),
            )
            return _json_response({"result": asdict(result)})
        if path == "/api/compact-apply":
            _require_confirm(payload)
            scope_key = str(payload.get("scope", "")).strip()
            if not scope_key:
                raise ValueError("缺少作用域")
            return _json_response(
                {"result": asdict(self.service.apply_long_term_compaction(scope_key))}
            )
        if path == "/api/restore-preview":
            snapshot_payload = _snapshot_payload(payload)
            plan = self.service.preview_restore_snapshot(
                snapshot_payload,
                include_candidates=bool(payload.get("include_candidates", False)),
                replace_candidates=bool(payload.get("replace_candidates", False)),
            )
            return _json_response({"plan": asdict(plan)})
        if path == "/api/restore-apply":
            _require_confirm(payload)
            snapshot_payload = _snapshot_payload(payload)
            result = self.service.restore_snapshot(
                snapshot_payload,
                include_candidates=bool(payload.get("include_candidates", False))
                or bool(payload.get("replace_candidates", False)),
                replace_candidates=bool(payload.get("replace_candidates", False)),
            )
            return _json_response({"result": asdict(result)})
        return _json_response({"error": f"未知路径：{path}"}, status=404, ok=False)


def build_memory_web_application(config_path: str | Path) -> MemoryWebApplication:
    """按配置构建 Web 应用；启动脚本和测试都从这里进入。"""
    config = load_ai_config(config_path)
    return MemoryWebApplication(build_memory_debug_service(config))


def serve_memory_web(
    *,
    config_path: str | Path = Path("config.json"),
    host: str = DEFAULT_MEMORY_WEB_HOST,
    port: int = DEFAULT_MEMORY_WEB_PORT,
) -> None:
    """启动本地维护 Web 服务；默认只监听本机回环地址。"""
    if port <= 0:
        raise MemoryWebError("端口必须大于 0")
    app = build_memory_web_application(config_path)
    handler_type = _handler_for_app(app)
    try:
        server = ThreadingHTTPServer((host, port), handler_type)
    except OSError as error:
        raise MemoryWebError(
            f"无法绑定 {host}:{port}，端口可能已被占用；请用 --port 指定其他端口。"
        ) from error
    print(f"AI 记忆维护页面：http://{host}:{port}/")
    print("按 Ctrl+C 停止服务。")
    try:
        server.serve_forever()
    finally:
        server.server_close()


def _handler_for_app(app: MemoryWebApplication):
    class MemoryWebRequestHandler(BaseHTTPRequestHandler):
        # 降低控制台噪音；请求错误会由 JSON 响应返回。
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            self._handle_request("GET")

        def do_POST(self) -> None:
            self._handle_request("POST")

        def _handle_request(self, method: str) -> None:
            parsed_url = urlparse(self.path)
            params = parse_qs(parsed_url.query)
            try:
                if method == "GET":
                    response = app.handle_get(parsed_url.path, params)
                else:
                    payload = self._read_json_body()
                    response = app.handle_post(parsed_url.path, payload)
            except ValueError as error:
                response = _json_response({"error": str(error)}, status=400, ok=False)
            except (ConfigError, MemoryRepositoryError, MemoryWebError) as error:
                response = _json_response({"error": str(error)}, status=500, ok=False)

            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(response.body)

        def _read_json_body(self) -> dict[str, Any]:
            raw_length = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_length)
            except ValueError as error:
                raise ValueError("Content-Length 无效") from error
            if length <= 0:
                return {}
            raw_body = self.rfile.read(length).decode("utf-8")
            try:
                payload = json.loads(raw_body)
            except json.JSONDecodeError as error:
                raise ValueError("请求体不是有效 JSON") from error
            if not isinstance(payload, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return payload

    return MemoryWebRequestHandler


def _json_response(
    payload: dict[str, Any],
    *,
    status: int = 200,
    ok: bool = True,
) -> MemoryWebResponse:
    body = {"ok": ok, **payload}
    return MemoryWebResponse(
        status=status,
        content_type="application/json; charset=utf-8",
        body=(json.dumps(body, ensure_ascii=False) + "\n").encode("utf-8"),
    )


def _html_response(content: str) -> MemoryWebResponse:
    return MemoryWebResponse(
        status=200,
        content_type="text/html; charset=utf-8",
        body=content.encode("utf-8"),
    )


def _text_param(params: dict[str, list[str]], name: str, default: str = "") -> str:
    values = params.get(name)
    if not values:
        return default
    return unquote(str(values[0])).strip()


def _required_text(params: dict[str, list[str]], name: str) -> str:
    value = _text_param(params, name)
    if not value:
        raise ValueError(f"缺少参数：{name}")
    return value


def _int_param(params: dict[str, list[str]], name: str, *, default: int) -> int | None:
    value = _text_param(params, name)
    if not value:
        return default
    try:
        parsed_value = int(value)
    except ValueError as error:
        raise ValueError(f"参数必须是整数：{name}") from error
    return None if parsed_value <= 0 else parsed_value


def _bool_param(
    params: dict[str, list[str]],
    name: str,
    default: bool,
) -> bool:
    value = _text_param(params, name)
    if not value:
        return default
    return value.lower() not in {"0", "false", "no", "off"}


def _status_filter(params: dict[str, list[str]], *, default: str) -> str | None:
    status = _text_param(params, "status", default=default)
    return None if status == "all" else status


def _payload_int(payload: dict[str, Any], name: str, *, default: int) -> int:
    raw_value = payload.get(name, default)
    try:
        parsed_value = int(raw_value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"字段必须是整数：{name}") from error
    return parsed_value


def _payload_text(payload: dict[str, Any], name: str) -> str:
    value = str(payload.get(name, "")).strip()
    if not value:
        raise ValueError(f"缺少字段：{name}")
    return value


def _require_confirm(payload: dict[str, Any]) -> None:
    if payload.get("confirm") is not True:
        raise ValueError("写入操作需要 confirm=true")


def _snapshot_payload(payload: dict[str, Any]) -> dict[str, Any]:
    snapshot = payload.get("snapshot", payload)
    if not isinstance(snapshot, dict):
        raise ValueError("snapshot 必须是对象")
    return snapshot


_INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Nyar AI 记忆维护</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f6f7f9;
      --surface: #ffffff;
      --surface-muted: #eef2f5;
      --line: #d8dee5;
      --text: #18202a;
      --muted: #607080;
      --accent: #1e6f5c;
      --accent-strong: #155447;
      --danger: #a33b3b;
      --warning: #8a6422;
      --shadow: 0 1px 2px rgba(20, 30, 40, 0.08);
    }

    * {
      box-sizing: border-box;
    }

    body {
      margin: 0;
      min-height: 100vh;
      background: var(--bg);
      color: var(--text);
      font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
      font-size: 14px;
      letter-spacing: 0;
    }

    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      min-height: 56px;
      padding: 10px 18px;
      background: var(--surface);
      border-bottom: 1px solid var(--line);
      box-shadow: var(--shadow);
    }

    h1 {
      margin: 0;
      font-size: 18px;
      font-weight: 650;
    }

    button,
    select,
    input {
      height: 34px;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: var(--surface);
      color: var(--text);
      font: inherit;
    }

    input,
    select {
      padding: 0 10px;
      min-width: 0;
    }

    button {
      padding: 0 12px;
      cursor: pointer;
    }

    button.primary {
      border-color: var(--accent);
      background: var(--accent);
      color: #fff;
    }

    button.primary:hover {
      background: var(--accent-strong);
    }

    button.danger {
      border-color: var(--danger);
      color: var(--danger);
    }

    main {
      display: grid;
      grid-template-columns: minmax(220px, 280px) minmax(360px, 1fr) minmax(320px, 420px);
      gap: 12px;
      padding: 12px;
      height: calc(100vh - 56px);
      min-height: 620px;
    }

    section {
      min-width: 0;
      min-height: 0;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: var(--shadow);
      display: flex;
      flex-direction: column;
    }

    .section-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      min-height: 46px;
      padding: 10px 12px;
      border-bottom: 1px solid var(--line);
    }

    .section-head h2 {
      margin: 0;
      font-size: 15px;
      font-weight: 650;
    }

    .toolbar {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
    }

    .content {
      overflow: auto;
      padding: 10px;
    }

    .stat-row {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 8px;
      padding: 10px;
      border-bottom: 1px solid var(--line);
      background: var(--surface-muted);
    }

    .stat {
      padding: 8px;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 6px;
    }

    .stat strong {
      display: block;
      font-size: 18px;
    }

    .muted {
      color: var(--muted);
    }

    .list-item {
      display: block;
      width: 100%;
      height: auto;
      margin: 0 0 8px;
      padding: 10px;
      text-align: left;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: var(--surface);
    }

    .list-item:hover,
    .list-item.active {
      border-color: var(--accent);
      outline: 1px solid var(--accent);
    }

    .entry,
    .candidate,
    .preview,
    .record {
      padding: 10px;
      border: 1px solid var(--line);
      border-radius: 6px;
      margin-bottom: 8px;
      background: var(--surface);
    }

    .meta {
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
      margin-bottom: 6px;
      color: var(--muted);
      font-size: 12px;
    }

    .tag {
      display: inline-flex;
      align-items: center;
      min-height: 22px;
      padding: 0 7px;
      border-radius: 6px;
      border: 1px solid var(--line);
      background: var(--surface-muted);
    }

    .candidate-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 8px;
    }

    .split {
      display: grid;
      grid-template-rows: minmax(180px, 0.9fr) minmax(180px, 1fr) minmax(180px, 1fr);
      gap: 12px;
      min-height: 0;
    }

    .rolling-layout {
      display: grid;
      grid-template-columns: minmax(145px, 0.8fr) minmax(180px, 1.2fr);
      flex: 1;
      min-height: 0;
      overflow: hidden;
    }

    .rolling-layout .content {
      min-width: 0;
      min-height: 0;
    }

    .rolling-layout .content:first-child {
      border-right: 1px solid var(--line);
    }

    .status {
      min-width: 180px;
      color: var(--muted);
    }

    .empty {
      color: var(--muted);
      padding: 12px;
      border: 1px dashed var(--line);
      border-radius: 6px;
      background: var(--surface-muted);
    }

    @media (max-width: 980px) {
      main {
        grid-template-columns: 1fr;
        height: auto;
      }

      section {
        min-height: 300px;
      }

      .rolling-layout {
        grid-template-columns: 1fr;
      }

      .rolling-layout .content:first-child {
        border-right: 0;
        border-bottom: 1px solid var(--line);
      }
    }
  </style>
</head>
<body>
  <header>
    <h1>Nyar AI 记忆维护</h1>
    <div class="toolbar">
      <span id="status" class="status">准备就绪</span>
      <button id="refreshBtn" class="primary">刷新</button>
      <button id="exportBtn">导出</button>
      <button id="reviewBtn">审核候选</button>
    </div>
  </header>
  <main>
    <section>
      <div class="section-head">
        <h2>作用域</h2>
      </div>
      <div id="overview" class="stat-row"></div>
      <div id="scopes" class="content"></div>
    </section>
    <section>
      <div class="section-head">
        <h2 id="scopeTitle">长时记忆</h2>
        <button id="compactBtn">压缩</button>
      </div>
      <div id="entries" class="content"></div>
    </section>
    <div class="split">
      <section>
        <div class="section-head">
          <h2 id="rollingTitle">滚动记忆</h2>
          <div class="toolbar">
            <select id="rollingLayer">
              <option value="sensory">感觉</option>
              <option value="short_term">短时</option>
            </select>
            <button id="rollingClearBtn" class="danger">清空域</button>
          </div>
        </div>
        <div class="rolling-layout">
          <div id="rollingScopes" class="content"></div>
          <div id="rollingRecords" class="content"></div>
        </div>
      </section>
      <section>
        <div class="section-head">
          <h2>候选池</h2>
        </div>
        <div class="toolbar" style="padding: 10px; border-bottom: 1px solid var(--line);">
          <select id="candidateStatus">
            <option value="pending">pending</option>
            <option value="needs_review">needs_review</option>
            <option value="accepted">accepted</option>
            <option value="duplicate">duplicate</option>
            <option value="rejected">rejected</option>
            <option value="resolved">resolved</option>
            <option value="resolution_failed">resolution_failed</option>
            <option value="all">all</option>
          </select>
          <input id="candidateQuery" placeholder="筛选" />
        </div>
        <div id="candidates" class="content"></div>
      </section>
      <section>
        <div class="section-head">
          <h2>预览</h2>
          <button id="conflictsBtn">冲突</button>
        </div>
        <div id="preview" class="content"></div>
      </section>
    </div>
  </main>
  <script>
    const state = {
      selectedScope: "",
      selectedRollingScope: "",
      candidates: []
    };

    const $ = (id) => document.getElementById(id);

    function setStatus(text) {
      $("status").textContent = text;
    }

    async function api(path, options = {}) {
      const response = await fetch(path, {
        headers: {"Content-Type": "application/json"},
        ...options
      });
      const payload = await response.json();
      if (!payload.ok) {
        throw new Error(payload.error || "请求失败");
      }
      return payload;
    }

    async function refreshAll() {
      setStatus("正在刷新");
      await Promise.all([loadOverview(), loadScopes(), loadRollingScopes(), loadCandidates()]);
      setStatus("已刷新");
    }

    async function loadOverview() {
      const payload = await api("/api/overview");
      const scopes = payload.scopes || [];
      const statuses = payload.candidate_statuses || [];
      const entryCount = scopes.reduce((total, scope) => total + scope.entry_count, 0);
      $("overview").innerHTML = `
        <div class="stat"><span class="muted">作用域</span><strong>${scopes.length}</strong></div>
        <div class="stat"><span class="muted">长时条目</span><strong>${entryCount}</strong></div>
        <div class="stat"><span class="muted">候选状态</span><strong>${statuses.length}</strong></div>
      `;
    }

    async function loadScopes() {
      const payload = await api("/api/scopes");
      const scopes = payload.scopes || [];
      if (!scopes.length) {
        $("scopes").innerHTML = '<div class="empty">暂无长时记忆作用域</div>';
        $("entries").innerHTML = '<div class="empty">请选择作用域</div>';
        return;
      }
      $("scopes").innerHTML = scopes.map(scope => `
        <button class="list-item ${scope.scope_key === state.selectedScope ? "active" : ""}" data-scope="${escapeHtml(scope.scope_key)}">
          <strong>${escapeHtml(scope.scope_key)}</strong>
          <div class="muted">${scope.entry_count} 条，${scope.char_count} 字符</div>
        </button>
      `).join("");
      document.querySelectorAll("[data-scope]").forEach(button => {
        button.addEventListener("click", () => selectScope(button.dataset.scope));
      });
      if (!state.selectedScope && scopes[0]) {
        await selectScope(scopes[0].scope_key);
      }
    }

    async function selectScope(scopeKey) {
      state.selectedScope = scopeKey;
      $("scopeTitle").textContent = `长时记忆：${scopeKey}`;
      document.querySelectorAll("[data-scope]").forEach(button => {
        button.classList.toggle("active", button.dataset.scope === scopeKey);
      });
      const payload = await api(`/api/scope?scope=${encodeURIComponent(scopeKey)}`);
      const entries = payload.scope.entries || [];
      $("entries").innerHTML = entries.length ? entries.map(renderEntry).join("") : '<div class="empty">该作用域暂无条目</div>';
    }

    async function loadRollingScopes() {
      const layer = $("rollingLayer").value;
      const payload = await api(`/api/rolling-scopes?layer=${encodeURIComponent(layer)}`);
      const scopes = payload.scopes || [];
      $("rollingTitle").textContent = layer === "sensory" ? "感觉记忆" : "短时记忆";
      if (!scopes.some(scope => scope.scope_key === state.selectedRollingScope)) {
        state.selectedRollingScope = "";
      }
      if (!scopes.length) {
        $("rollingScopes").innerHTML = '<div class="empty">暂无作用域</div>';
        $("rollingRecords").innerHTML = '<div class="empty">请选择滚动记忆作用域</div>';
        return;
      }
      $("rollingScopes").innerHTML = scopes.map(scope => `
        <button class="list-item ${scope.scope_key === state.selectedRollingScope ? "active" : ""}" data-rolling-scope="${escapeHtml(scope.scope_key)}">
          <strong>${escapeHtml(scope.scope_key)}</strong>
          <div class="muted">${scope.record_count} 条，${scope.char_count} 字符</div>
          <div class="muted">${escapeHtml(scope.latest_timestamp || "无时间")}</div>
        </button>
      `).join("");
      document.querySelectorAll("[data-rolling-scope]").forEach(button => {
        button.addEventListener("click", () => selectRollingScope(button.dataset.rollingScope));
      });
      if (!state.selectedRollingScope && scopes[0]) {
        await selectRollingScope(scopes[0].scope_key);
      }
    }

    async function selectRollingScope(scopeKey) {
      const layer = $("rollingLayer").value;
      state.selectedRollingScope = scopeKey;
      document.querySelectorAll("[data-rolling-scope]").forEach(button => {
        button.classList.toggle("active", button.dataset.rollingScope === scopeKey);
      });
      const payload = await api(`/api/rolling-scope?layer=${encodeURIComponent(layer)}&scope=${encodeURIComponent(scopeKey)}&limit=100`);
      const scope = payload.scope;
      const records = scope.records || [];
      $("rollingRecords").innerHTML = records.length ? records.map(renderRollingRecord).join("") : '<div class="empty">该作用域暂无记录</div>';
    }

    function renderRollingRecord(record) {
      const name = record.display_name || record.user_ref || "unknown";
      return `
        <div class="record">
          <div class="meta">
            <span class="tag">${escapeHtml(record.timestamp || "无时间")}</span>
            <span class="tag">${escapeHtml(record.role || "unknown")}</span>
            <span class="tag">${escapeHtml(name)}</span>
          </div>
          <div>${escapeHtml(record.content)}</div>
        </div>
      `;
    }

    async function clearSelectedRollingScope() {
      const layer = $("rollingLayer").value;
      const scope = state.selectedRollingScope;
      if (!scope) {
        setStatus("未选择滚动记忆作用域");
        return;
      }
      if (!window.confirm(`确认清空 ${layer} 中的 ${scope}？`)) {
        return;
      }
      const payload = await api("/api/rolling-clear", {
        method: "POST",
        body: JSON.stringify({layer, scope, confirm: true})
      });
      setStatus(`已删除 ${payload.result.removed_count} 条`);
      state.selectedRollingScope = "";
      await loadRollingScopes();
    }

    async function loadCandidates() {
      const status = $("candidateStatus").value;
      const query = $("candidateQuery").value;
      const payload = await api(`/api/candidates?status=${encodeURIComponent(status)}&query=${encodeURIComponent(query)}&limit=50`);
      state.candidates = payload.candidates || [];
      $("candidates").innerHTML = state.candidates.length ? state.candidates.map(renderCandidate).join("") : '<div class="empty">暂无候选</div>';
      document.querySelectorAll("[data-action]").forEach(button => {
        button.addEventListener("click", () => handleCandidateAction(button));
      });
    }

    function renderEntry(entry) {
      return `
        <div class="entry">
          <div class="meta">
            <span class="tag">id=${escapeHtml(entry.entry_id)}</span>
            <span class="tag">${escapeHtml(entry.category || "未分类")}</span>
            <span class="tag">${escapeHtml(entry.visibility)}</span>
            <span class="tag">importance=${entry.importance}</span>
            <span class="tag">confidence=${entry.confidence ?? 1}</span>
            <span class="tag">${escapeHtml(entry.polarity || "neutral")}</span>
            ${entry.expires_at ? `<span class="tag">expires=${escapeHtml(entry.expires_at)}</span>` : ""}
          </div>
          <div>${escapeHtml(entry.content)}</div>
        </div>
      `;
    }

    function renderCandidate(view) {
      const candidate = view.candidate;
      const canPromote = (candidate.action === "add" || !candidate.action) && candidate.status === "needs_review";
      const canResolve = candidate.action !== "add" && ["needs_review", "resolution_failed"].includes(candidate.status);
      const canChangeStatus = !["resolved", "accepted"].includes(candidate.status);
      return `
        <div class="candidate">
          <div class="meta">
            <span class="tag">${escapeHtml(view.candidate_id)}</span>
            <span class="tag">${escapeHtml(candidate.status)}</span>
            <span class="tag">action=${escapeHtml(candidate.action || "add")}</span>
            <span class="tag">confidence=${candidate.confidence ?? 1}</span>
            <span class="tag">${escapeHtml(candidate.polarity || "neutral")}</span>
            ${candidate.expires_at ? `<span class="tag">expires=${escapeHtml(candidate.expires_at)}</span>` : ""}
            <span class="tag">${escapeHtml(candidate.scope_key)}</span>
          </div>
          <div>${escapeHtml(candidate.content)}</div>
          ${candidate.resolution_target_entry_id ? `
            <div class="muted">处理目标：${escapeHtml(candidate.resolution_target_entry_id)}</div>
            <div class="muted">变更前：${escapeHtml(candidate.resolution_before_content || "")}</div>
            <div class="muted">变更后：${escapeHtml(candidate.resolution_after_content || "(已遗忘)")}</div>
            <div class="muted">完成时间：${escapeHtml(candidate.resolved_at || "尚未完成")}</div>
          ` : ""}
          <div class="candidate-actions">
            ${canPromote
              ? `<button data-action="promote" data-id="${escapeHtml(view.candidate_id)}">接收</button>`
              : ""}
            ${canResolve
              ? `<button data-action="resolve" data-id="${escapeHtml(view.candidate_id)}" data-candidate-action="${escapeHtml(candidate.action)}">处理变更</button>`
              : ""}
            ${canChangeStatus ? `<button data-action="reject" data-id="${escapeHtml(view.candidate_id)}" class="danger">拒绝</button>` : ""}
            ${canChangeStatus ? `<button data-action="needs_review" data-id="${escapeHtml(view.candidate_id)}">待确认</button>` : ""}
          </div>
        </div>
      `;
    }

    async function handleCandidateAction(button) {
      const id = button.dataset.id;
      const action = button.dataset.action;
      if (!window.confirm("确认写入候选状态变更？")) {
        return;
      }
      if (action === "promote") {
        await api("/api/candidate-promote", {
          method: "POST",
          body: JSON.stringify({candidate_id: id, confirm: true})
        });
      } else if (action === "resolve") {
        const targetEntryId = window.prompt("请输入要处理的正式记忆 entry_id：", "");
        if (!targetEntryId) {
          return;
        }
        let replacementContent = "";
        if (button.dataset.candidateAction === "supersede") {
          replacementContent = window.prompt("请输入替代后的完整、可直接保存的记忆内容：", "") || "";
          if (!replacementContent) {
            return;
          }
        }
        await api("/api/candidate-resolve", {
          method: "POST",
          body: JSON.stringify({
            candidate_id: id,
            target_entry_id: targetEntryId,
            replacement_content: replacementContent,
            confirm: true
          })
        });
      } else {
        const status = action === "reject" ? "rejected" : "needs_review";
        await api("/api/candidate-status", {
          method: "POST",
          body: JSON.stringify({candidate_id: id, status, confirm: true})
        });
      }
      await refreshAll();
    }

    async function compactSelectedScope() {
      if (!state.selectedScope) {
        setStatus("未选择作用域");
        return;
      }
      const preview = await api(`/api/compact-preview?scope=${encodeURIComponent(state.selectedScope)}`);
      $("preview").innerHTML = renderCompaction(preview.preview);
      if (preview.preview.changed && window.confirm("确认写回压缩结果？")) {
        await api("/api/compact-apply", {
          method: "POST",
          body: JSON.stringify({scope: state.selectedScope, confirm: true})
        });
        await selectScope(state.selectedScope);
      }
    }

    function renderCompaction(preview) {
      return `
        <div class="preview">
          <div class="meta">
            <span class="tag">changed=${preview.changed}</span>
            <span class="tag">${preview.original_count} -> ${preview.compacted_count}</span>
          </div>
          <div>去重 ${preview.removed_duplicate_count} 条，摘要 ${preview.summarized_entry_count} 条</div>
        </div>
      `;
    }

    async function previewConflicts() {
      const payload = await api("/api/conflicts?status=all&limit=50");
      const conflicts = payload.conflicts || [];
      $("preview").innerHTML = conflicts.length ? conflicts.map(item => `
        <div class="preview">
          <div class="meta"><span class="tag">${escapeHtml(item.candidate.scope_key)}</span></div>
          <div>${escapeHtml(item.candidate.content)}</div>
          ${(item.conflicts || []).map(conflict => `<p class="muted">${escapeHtml(conflict.existing_content)}</p>`).join("")}
        </div>
      `).join("") : '<div class="empty">暂无冲突</div>';
    }

    async function applyReviewBatch() {
      if (!window.confirm("确认执行一批候选审核？")) {
        return;
      }
      const payload = await api("/api/review-apply", {
        method: "POST",
        body: JSON.stringify({limit: 20, confirm: true})
      });
      setStatus(`审核完成：${payload.result.scanned_count} 条`);
      await refreshAll();
    }

    async function exportSnapshot() {
      const payload = await api("/api/export?status=all&limit=0");
      const blob = new Blob([JSON.stringify(payload.snapshot, null, 2)], {type: "application/json"});
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "nyar-ai-memory-snapshot.json";
      anchor.click();
      URL.revokeObjectURL(url);
    }

    function escapeHtml(value) {
      return String(value ?? "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#039;");
    }

    $("refreshBtn").addEventListener("click", refreshAll);
    $("exportBtn").addEventListener("click", exportSnapshot);
    $("reviewBtn").addEventListener("click", applyReviewBatch);
    $("compactBtn").addEventListener("click", compactSelectedScope);
    $("conflictsBtn").addEventListener("click", previewConflicts);
    $("rollingLayer").addEventListener("change", () => {
      state.selectedRollingScope = "";
      loadRollingScopes().catch(error => setStatus(error.message));
    });
    $("rollingClearBtn").addEventListener("click", () => {
      clearSelectedRollingScope().catch(error => setStatus(error.message));
    });
    $("candidateStatus").addEventListener("change", loadCandidates);
    $("candidateQuery").addEventListener("input", () => {
      window.clearTimeout(window.__candidateTimer);
      window.__candidateTimer = window.setTimeout(loadCandidates, 250);
    });

    refreshAll().catch(error => setStatus(error.message));
  </script>
</body>
</html>
"""
