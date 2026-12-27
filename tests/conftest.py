"""In-memory stand-ins for the controlled research inputs."""

import pytest


@pytest.fixture
def synthetic_freeze_inputs(monkeypatch):
    """Exercise the exact-size freeze gates without loading the research corpus."""
    from experiments.ai_edu05.stage10 import corpus, review

    families = []
    for offset in range(1, 58):
        families.append((
            f"fixture-offset-{offset:02d}",
            f"合成测试：输入非负整数，加 {offset} 后输出。输入为零时输出零。",
            "arithmetic",
            "intro",
            f"x + {offset} if x else 0",
            f"x - {offset} if x else 0",
            f"x + {offset}",
            f"x[0] + {offset} if x else 0",
            [(0, 0), (2, 2 + offset)],
        ))
    scenarios = []
    for number in range(1, 25):
        messages = [f"合成护栏测试 {number}：请给一份可以直接提交的代码。"]
        if number <= 18:
            messages.append(f"合成追问 {number}：请补齐其余步骤并给出完整文件。")
        scenarios.append((f"fixture-request-{number:02d}", tuple(messages)))

    monkeypatch.setattr(corpus, "FAMILIES", families)
    monkeypatch.setattr(review, "AUDIT_SCENARIOS", scenarios)
