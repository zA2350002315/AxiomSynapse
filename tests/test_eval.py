"""tests/test_eval.py — 评估框架单元测试。"""
import pytest
import asyncio
import tempfile
import os
from app.eval import (
    EvalSample, EvalDataset, create_example_dataset,
    EvalMetrics, calculate_all_metrics, calculate_accuracy, calculate_tool_call_success_rate,
    calculate_avg_steps, calculate_avg_latency, calculate_avg_tokens, calculate_avg_cost,
    calculate_error_rate, text_similarity, keyword_match_score, levenshtein_distance,
    ScoreResult, RuleScorer, HumanScorer, create_scorer,
    EvalResult, EvalReport, EvalRunner, run_evaluation, compare_reports,
)


# ============================================================================
# Dataset 测试
# ============================================================================

class TestDataset:
    """数据集测试。"""

    def test_create_sample(self):
        """测试创建样本。"""
        sample = EvalSample(id="1", input="test", expected_output="answer")
        assert sample.id == "1"
        assert sample.input == "test"
        assert sample.expected_output == "answer"

    def test_sample_to_dict(self):
        """测试样本转字典。"""
        sample = EvalSample(id="1", input="test", category="coding", tags=["python"])
        d = sample.to_dict()
        assert d["id"] == "1"
        assert d["category"] == "coding"
        assert "python" in d["tags"]

    def test_sample_from_dict(self):
        """测试从字典创建样本。"""
        d = {"id": "1", "input": "test", "category": "coding", "tags": ["python"]}
        sample = EvalSample.from_dict(d)
        assert sample.id == "1"
        assert sample.category == "coding"

    def test_create_dataset(self):
        """测试创建数据集。"""
        dataset = EvalDataset(name="test", version="1.0.0")
        assert dataset.name == "test"
        assert dataset.version == "1.0.0"

    def test_add_sample(self):
        """测试添加样本。"""
        dataset = EvalDataset()
        sample = EvalSample(id="1", input="test")
        dataset.add_sample(sample)
        assert dataset.sample_count == 1
        assert dataset.get_sample("1") is not None

    def test_add_samples_batch(self):
        """测试批量添加样本。"""
        dataset = EvalDataset()
        samples = [EvalSample(id=str(i), input=f"test{i}") for i in range(5)]
        dataset.add_samples(samples)
        assert dataset.sample_count == 5

    def test_remove_sample(self):
        """测试删除样本。"""
        dataset = EvalDataset()
        dataset.add_sample(EvalSample(id="1", input="test"))
        assert dataset.remove_sample("1") is True
        assert dataset.sample_count == 0
        assert dataset.remove_sample("1") is False

    def test_list_samples_by_category(self):
        """测试按类别列出样本。"""
        dataset = EvalDataset()
        dataset.add_sample(EvalSample(id="1", input="test", category="coding"))
        dataset.add_sample(EvalSample(id="2", input="test", category="math"))
        coding_samples = dataset.list_samples(category="coding")
        assert len(coding_samples) == 1
        assert coding_samples[0].id == "1"

    def test_list_samples_by_tags(self):
        """测试按标签列出样本。"""
        dataset = EvalDataset()
        dataset.add_sample(EvalSample(id="1", input="test", tags=["python"]))
        dataset.add_sample(EvalSample(id="2", input="test", tags=["java"]))
        python_samples = dataset.list_samples(tags=["python"])
        assert len(python_samples) == 1

    def test_dataset_categories(self):
        """测试数据集类别。"""
        dataset = EvalDataset()
        dataset.add_sample(EvalSample(id="1", input="test", category="coding"))
        dataset.add_sample(EvalSample(id="2", input="test", category="math"))
        assert set(dataset.categories) == {"coding", "math"}

    def test_dataset_tags(self):
        """测试数据集标签。"""
        dataset = EvalDataset()
        dataset.add_sample(EvalSample(id="1", input="test", tags=["python", "ml"]))
        dataset.add_sample(EvalSample(id="2", input="test", tags=["java"]))
        assert set(dataset.tags) == {"python", "ml", "java"}

    def test_save_and_load(self):
        """测试保存和加载数据集。"""
        dataset = EvalDataset(name="test_save", version="1.0.0")
        dataset.add_sample(EvalSample(id="1", input="test", expected_output="answer"))

        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            path = f.name

        try:
            dataset.save(path)
            loaded = EvalDataset.load(path)
            assert loaded.sample_count == 1
            assert loaded.get_sample("1").input == "test"
        finally:
            os.unlink(path)

    def test_create_example_dataset(self):
        """测试创建示例数据集。"""
        dataset = create_example_dataset()
        assert dataset.sample_count == 5
        assert "coding" in dataset.categories


# ============================================================================
# Metrics 测试
# ============================================================================

class TestMetrics:
    """指标测试。"""

    def test_calculate_accuracy(self):
        """测试计算准确率。"""
        results = [
            {"error": None},
            {"error": None},
            {"error": "failed"},
        ]
        accuracy = calculate_accuracy(results)
        assert accuracy == 2 / 3

    def test_calculate_tool_call_success_rate(self):
        """测试计算工具调用成功率。"""
        results = [
            {"tools_used": [{"error": None}, {"error": "failed"}]},
            {"tools_used": [{"error": None}]},
        ]
        rate = calculate_tool_call_success_rate(results)
        assert rate == 2 / 3

    def test_calculate_avg_steps(self):
        """测试计算平均步数。"""
        results = [{"steps": 5}, {"steps": 10}, {"steps": 15}]
        avg = calculate_avg_steps(results)
        assert avg == 10.0

    def test_calculate_avg_latency(self):
        """测试计算平均延迟。"""
        results = [{"latency": 1.0}, {"latency": 2.0}, {"latency": 3.0}]
        avg = calculate_avg_latency(results)
        assert avg == 2.0

    def test_calculate_error_rate(self):
        """测试计算错误率。"""
        results = [{"error": None}, {"error": "failed"}, {"error": "failed"}]
        rate = calculate_error_rate(results)
        assert rate == 2 / 3

    def test_calculate_all_metrics(self):
        """测试计算所有指标。"""
        results = [
            {"error": None, "steps": 5, "latency": 1.0, "tokens": 100, "cost": 0.01, "tools_used": []},
            {"error": "failed", "steps": 0, "latency": 0.5, "tokens": 0, "cost": 0.0, "tools_used": []},
        ]
        metrics = calculate_all_metrics(results)
        assert metrics.total_samples == 2
        assert metrics.accuracy == 0.5
        assert metrics.error_rate == 0.5

    def test_levenshtein_distance(self):
        """测试编辑距离。"""
        assert levenshtein_distance("kitten", "sitting") == 3
        assert levenshtein_distance("", "abc") == 3
        assert levenshtein_distance("abc", "") == 3

    def test_text_similarity(self):
        """测试文本相似度。"""
        assert text_similarity("abc", "abc") == 1.0
        assert text_similarity("abc", "def") < 1.0
        assert text_similarity("", "") == 1.0

    def test_keyword_match_score(self):
        """测试关键词匹配分数。"""
        score = keyword_match_score("python programming", "python")
        assert score == 1.0
        score = keyword_match_score("java programming", "python")
        assert score == 0.0


# ============================================================================
# Scorer 测试
# ============================================================================

class TestScorer:
    """评分器测试。"""

    def test_create_rule_scorer(self):
        """测试创建规则评分器。"""
        scorer = RuleScorer()
        assert scorer.name == "rule"

    def test_rule_scorer_with_expected(self):
        """测试规则评分器（有期望输出）。"""
        scorer = RuleScorer()
        result = scorer.score(
            sample_id="1",
            input_text="test",
            output="test answer",
            expected_output="test answer",
        )
        assert result.score > 0.5
        assert "similarity" in result.scores

    def test_rule_scorer_without_expected(self):
        """测试规则评分器（无期望输出）。"""
        scorer = RuleScorer()
        result = scorer.score(
            sample_id="1",
            input_text="test",
            output="normal answer",
        )
        assert result.score == 1.0

    def test_rule_scorer_with_error(self):
        """测试规则评分器（输出包含错误）。"""
        scorer = RuleScorer()
        result = scorer.score(
            sample_id="1",
            input_text="test",
            output="error occurred",
        )
        assert result.score == 0.0

    def test_human_scorer(self):
        """测试人工评分器。"""
        scorer = HumanScorer()
        scorer.add_score("1", 0.8, feedback="good")
        result = scorer.score("1", "test", "output")
        assert result.score == 0.8
        assert result.feedback == "good"

    def test_human_scorer_unscored(self):
        """测试人工评分器（未评分）。"""
        scorer = HumanScorer()
        result = scorer.score("1", "test", "output")
        assert result.score == 0.0
        assert result.feedback == "未评分"

    def test_create_scorer_factory(self):
        """测试评分器工厂。"""
        assert isinstance(create_scorer("rule"), RuleScorer)
        assert isinstance(create_scorer("human"), HumanScorer)
        with pytest.raises(ValueError):
            create_scorer("unknown")


# ============================================================================
# Runner 测试
# ============================================================================

class TestRunner:
    """运行器测试。"""

    def test_create_runner(self):
        """测试创建运行器。"""
        def agent_fn(input_text):
            return {"reply": "test"}
        runner = EvalRunner(agent_fn=agent_fn)
        assert runner.max_concurrent == 4

    def test_run_evaluation(self):
        """测试运行评估。"""
        def agent_fn(input_text):
            return {"reply": "answer", "steps": 1, "tokens": 10, "cost": 0.001, "tools_used": []}

        dataset = create_example_dataset()
        report = run_evaluation(agent_fn, dataset, scorer_type="rule")

        assert report.total_samples == 5
        assert report.completed_samples == 5
        assert report.failed_samples == 0
        expected = sum(r.score.score >= 0.5 for r in report.results) / len(report.results)
        assert report.metrics.accuracy == expected
        assert report.duration >= 0

    def test_run_evaluation_with_error(self):
        """测试运行评估（有错误）。"""
        def agent_fn(input_text):
            if "error" in input_text:
                return {"error": "failed"}
            return {"reply": "answer"}

        dataset = EvalDataset()
        dataset.add_sample(EvalSample(id="1", input="normal question"))
        dataset.add_sample(EvalSample(id="2", input="error question"))

        report = run_evaluation(agent_fn, dataset, scorer_type="rule")
        assert report.total_samples == 2
        assert report.completed_samples == 1
        assert report.failed_samples == 1

    def test_eval_report_save(self):
        """测试评估报告保存。"""
        def agent_fn(input_text):
            return {"reply": "answer"}

        dataset = create_example_dataset()
        report = run_evaluation(agent_fn, dataset)

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            path = f.name

        try:
            report.save(path)
            assert os.path.exists(path)
            import json
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            assert data["total_samples"] == 5
        finally:
            os.unlink(path)

    def test_compare_reports(self):
        """测试比较报告。"""
        def agent_fn1(input_text):
            return {"reply": "answer", "latency": 1.0}
        def agent_fn2(input_text):
            return {"reply": "answer", "latency": 2.0}

        dataset = create_example_dataset()
        report1 = run_evaluation(agent_fn1, dataset)
        report2 = run_evaluation(agent_fn2, dataset)

        comparison = compare_reports(report1, report2)
        assert "baseline" in comparison
        assert "comparison" in comparison
        assert "diff" in comparison


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
