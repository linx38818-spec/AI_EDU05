"""确定性测试替身。只供本地虚构开发演示。"""

import json

from .base import LLMResponse, prompt_hash
from .offline import OfflineClient


class ProgrammingDemoClient(OfflineClient):
    name = "programming-demo-fixed"

    def complete_sync(self, messages, *, model_hint="", max_tokens=800):
        data = json.loads(messages[-1]["content"])
        return LLMResponse(
            text=json.dumps({"hypothesis_id": data["allowed_ids"][0]}),
            model_name=self.name, model_version="1", prompt_hash=prompt_hash(messages),
            degraded=True,
        )
