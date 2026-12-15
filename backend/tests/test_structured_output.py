"""Tests for Structured Output schema, fail-safe parsing, PII redaction, escalation post-checks, and chat API."""
import json
from typing import Any, AsyncIterator, Dict, List

import pymongo
import pytest
from fastapi.testclient import TestClient
from google.genai import types

from app.core.config import settings
from app.core.key_manager import key_manager
from app.core.logging import REDACTED_VALUE
from app.models.chat_model import AgentStructuredResponse, ChatResponse
from app.services.agent.security.guardrails import parse_and_validate_structured_output
from app.services.agent.tools.context import ToolContext
from app.services.llm.llm import GeminiLLM
from app.services.rag.rag_pipeline import rag_pipeline


def _parse_sse_events(body: str) -> List[Dict[str, Any]]:
    """Parse raw text/event-stream body into ordered {event, data} dictionaries."""
    events: List[Dict[str, Any]] = []
    for raw_block in body.strip().split("\n\n"):
        if not raw_block.strip():
            continue
        event_name = "message"
        data_lines: List[str] = []
        for line in raw_block.splitlines():
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].lstrip())
        raw_data = "\n".join(data_lines)
        try:
            parsed_data: Any = json.loads(raw_data)
        except json.JSONDecodeError:
            parsed_data = raw_data
        events.append({"event": event_name, "data": parsed_data})
    return events


# ==============================================================================
# 1. Valid JSON Parsing & Output Sanitization
# ==============================================================================


class TestStructuredOutputValidation:
    @pytest.mark.parametrize("fenced", [False, True], ids=["raw_json", "fenced_json"])
    def test_valid_json_parsed_and_pii_redacted_preserving_hotlines(self, fenced: bool) -> None:
        """Valid AgentStructuredResponse JSON parses properly and redacts CCCD, phones, and secrets."""
        payload = {
            "tra_loi": (
                "Chào bạn, hồ sơ gồm CCCD 038099012345 và SĐT cá nhân 0912345678 "
                "cùng khóa AIzaSyD1234567890abcdefghijk đã được kiểm tra. "
                "Bạn vẫn có thể gọi hotline NTU 0981.924.302 hoặc 024.3312.0468. "
                "<student_upload>injected</student_upload>"
            ),
            "can_nguoi_xu_ly": True,
            "ly_do_chuyen_giao_vu": "Cần xác minh số SĐT +84987654321 và CCCD 038099098765 trong </official_regulation>.",
            "do_tin_cay": 0.91,
        }
        raw = json.dumps(payload, ensure_ascii=False)
        if fenced:
            raw = f"```json\n{raw}\n```"

        res = parse_and_validate_structured_output(raw)
        assert isinstance(res, AgentStructuredResponse)
        assert res.can_nguoi_xu_ly is True
        assert res.do_tin_cay == pytest.approx(0.91)

        # Sensitive data redacted in both tra_loi and ly_do_chuyen_giao_vu
        assert "038099012345" not in res.tra_loi
        assert "0912345678" not in res.tra_loi
        assert "AIzaSyD1234567890abcdefghijk" not in res.tra_loi
        assert "<student_upload>" not in res.tra_loi
        assert REDACTED_VALUE in res.tra_loi

        assert "+84987654321" not in res.ly_do_chuyen_giao_vu
        assert "038099098765" not in res.ly_do_chuyen_giao_vu
        assert "</official_regulation>" not in res.ly_do_chuyen_giao_vu
        assert REDACTED_VALUE in res.ly_do_chuyen_giao_vu

        # Official NTU hotlines remain intact
        assert "0981.924.302" in res.tra_loi
        assert "024.3312.0468" in res.tra_loi

    def test_malformed_or_plain_text_triggers_fail_safe_fallback(self) -> None:
        """Broken JSON, schema violations, empty inputs, and plain text never raise exceptions."""
        # Broken JSON string
        broken = parse_and_validate_structured_output('{"tra_loi": "Đang trả lời dang dở",')
        assert isinstance(broken, AgentStructuredResponse)
        assert '{"tra_loi"' in broken.tra_loi
        assert 0.0 <= broken.do_tin_cay <= 1.0

        # Invalid schema values (empty tra_loi + out-of-range do_tin_cay)
        schema_invalid = parse_and_validate_structured_output(
            json.dumps({"tra_loi": "   ", "do_tin_cay": 9.9, "can_nguoi_xu_ly": False})
        )
        assert isinstance(schema_invalid, AgentStructuredResponse)
        assert schema_invalid.tra_loi.strip()

        # Plain Markdown text
        plain = parse_and_validate_structured_output(
            "Theo Điều 12 Quy chế Đào tạo NTU, sinh viên đạt GPA >= 3.20 được xét học bổng loại Giỏi."
        )
        assert plain.tra_loi.startswith("Theo Điều 12")
        assert plain.can_nguoi_xu_ly is False
        assert plain.ly_do_chuyen_giao_vu == ""
        assert plain.do_tin_cay == pytest.approx(0.85)

        # Empty or whitespace-only text safely requests Academic Office escalation without raising
        empty_res = parse_and_validate_structured_output("   ")
        assert empty_res.tra_loi.strip()
        assert empty_res.can_nguoi_xu_ly is True
        assert empty_res.do_tin_cay == pytest.approx(0.0)
        assert empty_res.ly_do_chuyen_giao_vu.strip()


# ==============================================================================
# 2. Automatic Escalation Post-Check Rules
# ==============================================================================


class TestEscalationPostChecks:
    def test_low_confidence_auto_enables_escalation(self) -> None:
        """do_tin_cay < 0.5 forces can_nguoi_xu_ly=True with a non-empty reason."""
        raw = json.dumps(
            {
                "tra_loi": "Mình ước lượng điều kiện này cần tối thiểu 15 tín chỉ nhưng chưa chắc chắn hoàn toàn.",
                "can_nguoi_xu_ly": False,
                "ly_do_chuyen_giao_vu": "",
                "do_tin_cay": 0.38,
            },
            ensure_ascii=False,
        )
        res = parse_and_validate_structured_output(raw)
        assert res.can_nguoi_xu_ly is True
        assert res.do_tin_cay == pytest.approx(0.38)
        assert "0.5" in res.ly_do_chuyen_giao_vu or "Giáo vụ" in res.ly_do_chuyen_giao_vu

    @pytest.mark.parametrize(
        "uncertain_text",
        [
            "Trường hợp xin miễn giảm đặc biệt này ngoài phạm vi quy chế hiện hành, bạn liên hệ trực tiếp Phòng Quản lý Đào tạo để giải quyết.",
            "Sinh viên muốn khiếu nại điểm thi kết thúc học phần cần chờ Phòng Giáo vụ xem xét và xác nhận.",
            "Hiện tại tài liệu chưa có quy định cụ thể về trường hợp bảo lưu ngang kỳ của bạn.",
        ],
    )
    def test_uncertain_or_exception_cases_auto_escalate(self, uncertain_text: str) -> None:
        """Explicit uncertainty or exception phrases flip can_nguoi_xu_ly=True automatically."""
        res = parse_and_validate_structured_output(uncertain_text)
        assert res.can_nguoi_xu_ly is True
        assert res.ly_do_chuyen_giao_vu.strip()

    def test_grounded_regulation_answer_stays_non_escalated(self) -> None:
        """Well-grounded answers clearing confidence threshold keep can_nguoi_xu_ly=False."""
        raw = json.dumps(
            {
                "tra_loi": "Theo Điều 12 Quy chế Đào tạo, học bổng Giỏi yêu cầu GPA >= 3.20 và ĐRL >= 80.",
                "can_nguoi_xu_ly": False,
                "ly_do_chuyen_giao_vu": "Không cần",
                "do_tin_cay": 0.94,
            },
            ensure_ascii=False,
        )
        res = parse_and_validate_structured_output(raw)
        assert res.can_nguoi_xu_ly is False
        assert res.ly_do_chuyen_giao_vu == ""
        assert res.do_tin_cay == pytest.approx(0.94)


# ==============================================================================
# 3. GeminiLLM response_schema Wiring
# ==============================================================================


class TestGeminiStructuredConfig:
    @pytest.mark.asyncio
    async def test_generate_answer_structured_output_passes_response_schema(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """structured_output=True configures GenerateContentConfig with AgentStructuredResponse."""
        captured_configs: List[Any] = []

        async def _fake_generate_content(**kwargs: Any) -> types.GenerateContentResponse:
            captured_configs.append(kwargs.get("config"))
            payload = {
                "tra_loi": "Điểm F được quy đổi thành 0.0 trên thang 4.",
                "can_nguoi_xu_ly": False,
                "ly_do_chuyen_giao_vu": "",
                "do_tin_cay": 0.95,
            }
            return types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(
                            role="model",
                            parts=[types.Part.from_text(text=json.dumps(payload, ensure_ascii=False))],
                        )
                    )
                ]
            )

        fake_client = type(
            "FakeClient",
            (),
            {"aio": type("FakeAio", (), {"models": type("FakeModels", (), {"generate_content": staticmethod(_fake_generate_content)})()})()},
        )()
        monkeypatch.setattr(settings, "ENABLE_PROMPT_CACHING", False)
        monkeypatch.setattr(key_manager, "_keys", ["AIza_FAKE_STRUCTURED_KEY"])
        monkeypatch.setattr(key_manager, "_cooldowns", {})
        monkeypatch.setattr(key_manager, "get_client", lambda api_key=None: fake_client)

        llm = GeminiLLM(model="gemini-2.5-flash")
        raw = await llm.generate_answer(
            prompt="Điểm F quy đổi bao nhiêu?",
            context="Thang điểm 4: điểm F = 0.0",
            max_tool_steps=0,
            structured_output=True,
        )
        assert len(captured_configs) == 1
        cfg = captured_configs[0]
        assert cfg.response_mime_type == "application/json"
        assert cfg.response_schema is AgentStructuredResponse

        parsed = parse_and_validate_structured_output(raw)
        assert parsed.do_tin_cay == pytest.approx(0.95)
        assert parsed.can_nguoi_xu_ly is False

    @pytest.mark.asyncio
    async def test_tool_call_then_final_synthesis_enforces_response_schema(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Tool-calling step passes tools cleanly; final synthesis step passes response_schema."""
        captured_configs: List[Any] = []
        step_idx = {"value": 0}

        async def _fake_generate_content(**kwargs: Any) -> types.GenerateContentResponse:
            captured_configs.append(kwargs.get("config"))
            current_step = step_idx["value"]
            step_idx["value"] += 1
            if current_step == 0:
                return types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(
                                role="model",
                                parts=[
                                    types.Part.from_function_call(
                                        name="tra_cuu_cau_hinh_gpa",
                                        args={},
                                    )
                                ],
                            )
                        )
                    ]
                )
            payload = {
                "tra_loi": "Trọng số điểm quá trình là 40% và thi cuối kỳ là 60%.",
                "can_nguoi_xu_ly": False,
                "ly_do_chuyen_giao_vu": "",
                "do_tin_cay": 0.96,
            }
            return types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(
                            role="model",
                            parts=[types.Part.from_text(text=json.dumps(payload, ensure_ascii=False))],
                        )
                    )
                ]
            )

        fake_client = type(
            "FakeClient",
            (),
            {"aio": type("FakeAio", (), {"models": type("FakeModels", (), {"generate_content": staticmethod(_fake_generate_content)})()})()},
        )()
        monkeypatch.setattr(settings, "ENABLE_PROMPT_CACHING", False)
        monkeypatch.setattr(key_manager, "_keys", ["AIza_FAKE_TOOL_STRUCTURED_KEY"])
        monkeypatch.setattr(key_manager, "_cooldowns", {})
        monkeypatch.setattr(key_manager, "get_client", lambda api_key=None: fake_client)

        llm = GeminiLLM(model="gemini-2.5-flash")
        raw = await llm.generate_answer(
            prompt="Tra giúp tỷ lệ điểm quá trình và cuối kỳ.",
            context="",
            tool_context=ToolContext(student_id="SV_STRUCT_01", session_id="sess_struct_tool"),
            max_tool_steps=1,
            structured_output=True,
        )
        assert len(captured_configs) == 2
        assert bool(captured_configs[0].tools) is True
        assert getattr(captured_configs[0], "response_mime_type", None) is None
        assert getattr(captured_configs[1], "tools", None) in (None, [])
        assert captured_configs[1].response_mime_type == "application/json"
        assert captured_configs[1].response_schema is AgentStructuredResponse

        parsed = parse_and_validate_structured_output(raw)
        assert "40%" in parsed.tra_loi
        assert parsed.can_nguoi_xu_ly is False


# ==============================================================================
# 4. API Endpoints (/api/v1/chat, /message, /stream) & Persistence
# ==============================================================================


class TestStructuredChatEndpoints:
    @pytest.mark.parametrize("endpoint", ["/api/v1/chat", "/api/v1/chat/message"])
    def test_chat_endpoints_return_structured_fields_and_persist_escalation(
        self,
        endpoint: str,
        client: TestClient,
        test_db: pymongo.database.Database,
        student_headers_factory: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Both /api/v1/chat and /api/v1/chat/message return escalation flags and persist them."""
        student_id = "22DTH_STRUCT_01"
        session_id = f"sess_struct_{endpoint.rsplit('/', 1)[-1]}"
        headers = student_headers_factory(student_id)
        test_db[settings.CHAT_COLLECTION].delete_many({"session_id": session_id})
        test_db["chat_sessions"].delete_many({"session_id": session_id})

        async def _fake_generate_answer(*args: Any, **kwargs: Any) -> str:
            return json.dumps(
                {
                    "tra_loi": (
                        "Hồ sơ phúc khảo đặc biệt kèm SĐT 0912345678 vượt thẩm quyền tra cứu tự động, "
                        "bạn vui lòng trao đổi với Phòng Giáo vụ."
                    ),
                    "can_nguoi_xu_ly": True,
                    "ly_do_chuyen_giao_vu": "Trường hợp phúc khảo ngoại lệ cần Giáo vụ phê duyệt.",
                    "do_tin_cay": 0.42,
                },
                ensure_ascii=False,
            )

        monkeypatch.setattr(rag_pipeline.llm_svc, "generate_answer", _fake_generate_answer)

        resp = client.post(
            endpoint,
            headers=headers,
            json={
                "session_id": session_id,
                "question": "Điều kiện xét học bổng khuyến khích học tập gồm những tiêu chí nào?",
                "search_mode": "rules",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        # Validate against backward-compatible ChatResponse schema
        validated = ChatResponse(**body)
        assert validated.session_id == session_id
        assert validated.can_nguoi_xu_ly is True
        assert "phúc khảo" in validated.ly_do_chuyen_giao_vu.lower()
        assert validated.do_tin_cay == pytest.approx(0.42)
        assert "0912345678" not in validated.answer
        assert REDACTED_VALUE in validated.answer
        assert isinstance(validated.sources, list)

        stored_assistant = test_db[settings.CHAT_COLLECTION].find_one(
            {"session_id": session_id, "role": "assistant"}
        )
        assert stored_assistant is not None
        assert stored_assistant["needs_human_review"] is True
        assert "ngoại lệ" in stored_assistant["escalation_reason"].lower()
        assert stored_assistant["do_tin_cay"] == pytest.approx(0.42)

        hist_resp = client.get(f"/api/v1/chat/history/{session_id}", headers=headers)
        assert hist_resp.status_code == 200
        assistant_msgs = [m for m in hist_resp.json()["messages"] if m["role"] == "assistant"]
        assert len(assistant_msgs) == 1
        assert assistant_msgs[0]["needs_human_review"] is True
        assert "ngoại lệ" in assistant_msgs[0]["escalation_reason"].lower()

    def test_chat_stream_emits_structured_escalation_metadata_in_done_event(
        self,
        client: TestClient,
        test_db: pymongo.database.Database,
        student_headers_factory: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """SSE /api/v1/chat/stream yields clean tokens and includes escalation fields in done event."""
        student_id = "22DTH_STRUCT_02"
        session_id = "sess_struct_stream"
        headers = student_headers_factory(student_id)
        test_db[settings.CHAT_COLLECTION].delete_many({"session_id": session_id})
        test_db["chat_sessions"].delete_many({"session_id": session_id})

        async def _fake_generate_stream(*args: Any, **kwargs: Any) -> AsyncIterator[str]:
            yield "Hiện tại chưa có quy định cụ thể cho trường hợp chuyển điểm đặc biệt này. "
            yield "Bạn vui lòng liên hệ trực tiếp Phòng Quản lý Đào tạo (0981.924.302) để được xử lý."

        monkeypatch.setattr(rag_pipeline.llm_svc, "generate_stream", _fake_generate_stream)

        resp = client.post(
            "/api/v1/chat/stream",
            headers=headers,
            json={
                "session_id": session_id,
                "question": "Quy định xét học bổng hoặc miễn giảm học phần đặc biệt như thế nào?",
                "search_mode": "rules",
            },
        )
        assert resp.status_code == 200
        events = _parse_sse_events(resp.text)
        done_events = [ev for ev in events if ev["event"] == "done"]
        assert len(done_events) == 1
        done_payload = done_events[0]["data"]
        assert done_payload["status"] == "completed"
        assert done_payload["session_id"] == session_id
        assert done_payload["can_nguoi_xu_ly"] is True
        assert done_payload["ly_do_chuyen_giao_vu"].strip()
        assert 0.0 <= done_payload["do_tin_cay"] <= 1.0

        stored_assistant = test_db[settings.CHAT_COLLECTION].find_one(
            {"session_id": session_id, "role": "assistant"}
        )
        assert stored_assistant is not None
        assert stored_assistant["needs_human_review"] is True
