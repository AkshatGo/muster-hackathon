# muster-sdk

Two settings and your agent runs inside a signed plan:

```python
from muster_sdk import Muster

m = Muster(api_key="msk_...", base_url="http://localhost:8080")

with m.work_order(task_type="return_batch", source="returns_queue") as wo:
    wo.wait_for_signature()
    agent.run(wo.instructions, client=wo.openai_client(), tools=wo.tools())
```

`wo.openai_client()` returns an OpenAI client pointed at Muster's model plug, so token
use and cost are journalled against the task and a looping agent is stopped by the
breaker. `wo.tools()` returns the tool schemas derived from the signed lines — every
tool the agent can see is a line a person approved.

Install: `pip install muster-sdk` (add `[openai]` or `[anthropic]` for the typed clients).
