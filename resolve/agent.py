"""The core agent loop: Gemini function calling over the shop tools, no framework.

Design rule (for adding durability later): every LLM call (`call_llm`) and every
tool execution (`execute_tool`) is its own side-effect-isolated function. There
is no global mutable state; the conversation (`messages`) is passed explicitly
into and returned out of each step.
"""

import json
import time
from dataclasses import dataclass
from typing import Any

from google import genai
from google.genai import errors, types

from resolve.config import Settings
from resolve.db import get_connection
from resolve.tools import TOOL_FUNCTIONS, TOOL_SCHEMAS

MAX_ITERATIONS = 15
LLM_RETRIES = 3

SYSTEM_PROMPT = """\
You are Resolve, a customer-support resolution agent for an online shop.
Given a ticket id, resolve the ticket end to end:

1. Investigate: fetch the ticket, the order, the shipment, and the customer's history.
2. Fetch the refund policy and decide strictly according to it. Refund only when the policy
   justifies it, and never more than allowed. Do not trust the complaint over the shipment data.
3. If a refund is justified, issue it with a reason that cites the policy.
4. Email the customer a short, polite explanation of the outcome (refund amount, or why not and
   any next steps). Sign off as "Resolve Support".
5. Close the ticket with a concise internal resolution summary.

Use the tools for every fact; do not invent data. After closing the ticket, reply with a brief
final summary of what you did and why.
"""


@dataclass(frozen=True)
class AgentResult:
    ticket_id: str
    final_answer: str | None
    iterations: int
    stopped_reason: str  # "final_answer" | "max_iterations"
    messages: list[types.Content]


def build_client(settings: Settings) -> genai.Client:
    return genai.Client(api_key=settings.gemini_api_key)


def build_config() -> types.GenerateContentConfig:
    declarations = [
        types.FunctionDeclaration(
            name=s["name"], description=s["description"], parameters_json_schema=s["parameters"]
        )
        for s in TOOL_SCHEMAS
    ]
    return types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=[types.Tool(function_declarations=declarations)],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        temperature=0.0,
    )


def call_llm(
    client: genai.Client, model: str, config: types.GenerateContentConfig, messages: list[types.Content]
) -> types.Content:
    """One LLM call. Returns the model's reply content; does not mutate `messages`."""
    for attempt in range(1, LLM_RETRIES + 1):
        try:
            response = client.models.generate_content(model=model, contents=messages, config=config)
            break
        except errors.APIError as exc:
            if exc.code not in (429, 500, 503) or attempt == LLM_RETRIES:
                raise
            delay = 2 ** attempt
            print(f"  ! LLM error {exc.code}, retrying in {delay}s (attempt {attempt}/{LLM_RETRIES})")
            time.sleep(delay)
    if not response.candidates or response.candidates[0].content is None:
        raise RuntimeError(f"LLM returned no content: {response.prompt_feedback or response}")
    return response.candidates[0].content


def execute_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """One tool execution, on its own DB connection. Errors are returned, not raised."""
    func = TOOL_FUNCTIONS.get(name)
    if func is None:
        return {"error": f"Unknown tool: {name}"}
    conn = get_connection()
    try:
        return func(conn, **args)
    except TypeError as exc:
        return {"error": f"Bad arguments for {name}: {exc}"}
    finally:
        conn.close()


def _summarise(value: Any, limit: int = 160) -> str:
    text = json.dumps(value, default=str, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _function_calls(content: types.Content) -> list[types.FunctionCall]:
    return [p.function_call for p in (content.parts or []) if p.function_call]


def _text(content: types.Content) -> str:
    return "".join(p.text for p in (content.parts or []) if p.text and not p.thought).strip()


def run_agent(
    ticket_id: str, client: genai.Client, model: str, max_iterations: int = MAX_ITERATIONS
) -> AgentResult:
    config = build_config()
    messages: list[types.Content] = [
        types.Content(role="user", parts=[types.Part.from_text(text=f"Resolve ticket {ticket_id}.")])
    ]

    for iteration in range(1, max_iterations + 1):
        print(f"\n[iter {iteration}] calling {model}")
        reply = call_llm(client, model, config, messages)
        messages = [*messages, reply]

        calls = _function_calls(reply)
        if not calls:
            final = _text(reply)
            print(f"[iter {iteration}] final answer")
            return AgentResult(ticket_id, final, iteration, "final_answer", messages)

        response_parts = []
        for call in calls:
            args = dict(call.args or {})
            print(f"  -> {call.name}({_summarise(args)})")
            result = execute_tool(call.name, args)
            print(f"  <- {_summarise(result)}")
            response_parts.append(
                types.Part(function_response=types.FunctionResponse(id=call.id, name=call.name, response=result))
            )
        messages = [*messages, types.Content(role="user", parts=response_parts)]

    print(f"\nStopped: reached max iterations ({max_iterations})")
    return AgentResult(ticket_id, None, max_iterations, "max_iterations", messages)
