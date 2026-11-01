"""T4.1：必经模型分析、长短边界、结构校验和 FTS 概念接入验收。"""

from contextlib import closing
from dataclasses import FrozenInstanceError
import json

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
import pytest

from intellect.core import error_codes
from intellect.core.config import FtsConfig, TokenizationConfig
from intellect.db import connect_database, initialize_database
from intellect.knowledge.fts import refresh_knowledge
from intellect.qa import QuestionUnderstandingError, QuestionUnderstandingService
from intellect.search.fts import FtsSearchService
from intellect.search.tokenization import TextTokenizer


def model_reply(value, calls):
    """提供固定完整模型输出并保留提示词，用于确认每个问题都调用分析模型。"""
    def invoke(prompt):
        """记录实际 LangChain 提示词，再返回测试输出。"""
        calls.append(prompt.to_messages())
        return value

    return RunnableLambda(invoke)


def valid_reply(*, concepts=None, categories=None):
    """构造不引入意图枚举的完整 JSON 输出，可选分类缺省为空。"""
    return json.dumps({"intent": "理解概念之间的关系", "concepts": concepts or ["Alpha", "Beta"],
                       "categories": categories or []}, ensure_ascii=False)


class TestUnderstanding:
    @pytest.mark.parametrize("question,is_long", [("Alpha Beta Gamma Delta", False),
                                                  ("Alpha Beta Gamma Delta Epsilon", True)])
    def test_boundary_and_mandatory_analysis(self, question, is_long):
        """默认阈值为 4，长短问题都必须调用意图/概念模型，保留原始问题和词序。"""
        calls = []
        result = QuestionUnderstandingService(model_reply(valid_reply(), calls)).understand(question)
        assert result.is_long is is_long
        assert result.question == question and result.terms == tuple(question.split())
        assert result.intent == "理解概念之间的关系"
        assert result.concepts == ("Alpha", "Beta") and result.categories == ()
        assert len(calls) == 1 and question in calls[0][1].content
        assert ("2–4" in calls[0][0].content) is is_long
        with pytest.raises(FrozenInstanceError):
            result.intent = "覆盖"

    @pytest.mark.parametrize("count", [2, 3, 4])
    def test_long_question_concept_count(self, count):
        """长问题接受设计规定的 2–4 个概念，不裁剪模型的有效完整表达。"""
        concepts = [f"概念 {i}，条件不省略" for i in range(count)]
        service = QuestionUnderstandingService(model_reply(AIMessage(content=valid_reply(concepts=concepts)), []))
        result = service.understand("Alpha Beta Gamma Delta Epsilon")
        assert result.concepts == tuple(concepts)

    @pytest.mark.parametrize("count", [1, 5])
    def test_long_invalid_count_is_not_truncated(self, count):
        """长问题概念数量越界时失败，不截断或用原问题绕过分析。"""
        service = QuestionUnderstandingService(model_reply(valid_reply(concepts=[str(i) for i in range(count)]), []))
        with pytest.raises(QuestionUnderstandingError):
            service.understand("Alpha Beta Gamma Delta Epsilon")

    def test_shared_tokenizer_stopwords_and_config_snapshot(self, tmp_path):
        """长度判据与 FTS 共用去停用词后的词数，构造后不受外部配置对象修改影响。"""
        stopwords = tmp_path / "stopwords.txt"
        stopwords.write_text("Gamma\nDelta\nEpsilon\n", encoding="utf-8")
        tokenizer = TextTokenizer(TokenizationConfig(stopwords_path=str(stopwords)))
        config = FtsConfig(short_question_max_terms=2)
        calls = []
        service = QuestionUnderstandingService(model_reply(valid_reply(), calls), config=config, tokenizer=tokenizer)
        config.short_question_max_terms = 1
        result = service.understand("Alpha Beta Gamma Delta Epsilon")
        assert result.terms == ("Alpha", "Beta") and not result.is_long
        assert service.tokenizer is tokenizer and len(calls) == 1

    def test_repeated_terms_match_fts_length_rule(self):
        """重复词也按现有 FTS 词数口径计数，不擅自去重改变长短判据。"""
        result = QuestionUnderstandingService(model_reply(valid_reply(), [])).understand("Alpha Alpha Alpha Alpha Alpha")
        assert len(result.terms) == 5 and result.is_long

    def test_optional_categories_are_only_hints(self):
        """模型返回分类名称提示，不修改名称、自动映射 ID 或产生硬过滤。"""
        result = QuestionUnderstandingService(model_reply(valid_reply(categories=["数据库", "并发"]), [])).understand("Alpha")
        assert result.categories == ("数据库", "并发")

    @pytest.mark.parametrize("question", [None, 1, "", "  \n\t"])
    def test_bad_question_does_not_call_model(self, question):
        """非法问题在模型调用之前拒绝，避免无意义请求。"""
        calls = []
        with pytest.raises(QuestionUnderstandingError):
            QuestionUnderstandingService(model_reply(valid_reply(), calls)).understand(question)
        assert calls == []


class TestOutputValidation:
    @pytest.mark.parametrize("raw", [
        '{"intent":"分析","concepts":["概念"]',
        '```json\n{"intent":"分析","concepts":["概念"]}\n```',
        '{"intent":"分析","intent":"重复","concepts":["概念"]}',
        '{"intent":"分析","concepts":["概念"],"extra":NaN}',
        '[]', '{}', '{"intent":" ","concepts":["概念"]}',
        '{"intent":"分析","concepts":[]}', '{"intent":"分析","concepts":[1]}',
        '{"intent":"分析","concepts":[" "]}', '{"intent":"分析","concepts":"概念"}',
        '{"intent":"分析","concepts":["概念"],"categories":[""]}',
        '{"intent":"分析","concepts":["概念"],"categories":null}',
        '{"intent":"分析","concepts":["概念"],"unknown":true}',
    ])
    def test_malformed_output_fails(self, raw):
        """截断、重复键、额外字段或错误结构不能成为成功分析结果。"""
        with pytest.raises(QuestionUnderstandingError) as error:
            QuestionUnderstandingService(model_reply(raw, [])).understand("Alpha")
        assert error.value.code == error_codes.QUESTION_UNDERSTANDING_FAILED
        assert error.value.__cause__ is not None

    def test_model_exception_is_not_hidden(self):
        """模型调用失败转稳定业务错误，不返回伪造意图或静默降级。"""
        def fail(prompt):
            """模拟外部模型依赖失败。"""
            raise RuntimeError("model unavailable")

        with pytest.raises(QuestionUnderstandingError) as error:
            QuestionUnderstandingService(RunnableLambda(fail)).understand("Alpha")
        assert isinstance(error.value.__cause__, RuntimeError)

    def test_invalid_model_is_rejected(self):
        """构造时只接受明确的 LangChain Runnable 契约。"""
        with pytest.raises(QuestionUnderstandingError):
            QuestionUnderstandingService(None)


class TestFtsIntegration:
    def test_concepts_can_feed_existing_global_fts(self, tmp_path):
        """长问题概念分别接入既有 FTS；未识别分类仍全局检索，不写问答或知识。"""
        path = tmp_path / "understanding.db"
        initialize_database(path)
        with closing(connect_database(path)) as connection:
            ids = []
            with connection:
                for content in ("Alpha", "Beta"):
                    kid = connection.execute("INSERT INTO knowledge DEFAULT VALUES").lastrowid
                    vid = connection.execute(
                        "INSERT INTO knowledge_version (knowledge_id,version_no,content,content_hash,change_type) "
                        "VALUES (?,1,?,'hash',0)", (kid, content),
                    ).lastrowid
                    connection.execute("UPDATE knowledge SET current_version_id = ? WHERE id = ?", (vid, kid))
                    refresh_knowledge(connection, kid)
                    ids.append(kid)
            calls = []
            question = "Alpha Beta Gamma Delta Epsilon"
            result = QuestionUnderstandingService(model_reply(valid_reply(), calls)).understand(question)
            changes = connection.total_changes

            def concepts(original_question):
                """把已完成必经分析的概念传给 FTS，避免重复模型调用。"""
                assert original_question == result.question
                return result.concepts

            hits = FtsSearchService(connection, concept_extractor=concepts).search(question)
            assert {hit.knowledge_id for hit in hits} == set(ids)
            assert not result.categories and len(calls) == 1
            assert connection.total_changes == changes
            assert connection.execute("SELECT count(*) FROM qa_record").fetchone()[0] == 0
