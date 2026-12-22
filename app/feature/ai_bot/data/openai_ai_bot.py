import asyncio
import json
import re
from dataclasses import dataclass
from inspect import signature
from typing import Any, override

from agents import (
  Agent,
  FunctionToolResult,
  ModelSettings,
  OpenAIChatCompletionsModel,
  RunConfig,
  RunContextWrapper,
  Runner,
  RunResult,
  SessionABC,
  Tool,
  ToolsToFinalOutputResult,
  TResponseInputItem,
  function_tool,
)
from agents.mcp import (
  MCPServer,
  MCPServerSse,
  MCPServerStdio,
  MCPServerStreamableHttp,
  create_static_tool_filter,
)
from agents.tracing import TracingConfig
from httpx import AsyncClient, Request, Response
from loguru import logger
from openai import AsyncOpenAI
from openai.types import Reasoning

from app.core.model import EventBus, Modality, StreamContext, StreamEvent
from app.core.model.keys import Config
from app.core.monitoring import counter, gauge
from app.feature.ai_bot.data.context_session import ContextSession
from app.feature.ai_bot.domain import AiBot
from app.feature.ai_bot.model import AiBotEvent, AiBotRequest, AiBotResponse
from app.feature.encode.domain import EventsEncoder
from app.feature.encode.model import BaseContent, Message, TextContent
from app.feature.memory.data.memory_consolidation_provider import _SERVICE_BOTS
from app.feature.memory.domain import MemoryStore
from app.feature.memory.model import MemoryContextPacket
from app.feature.tool.domain import ToolServer
from app.feature.tool.model import ToolDescription

_MENTION_RE = re.compile(r"@([A-Za-zА-Яа-яЁё0-9_]{2,32})")

ai_bot_respond_time = gauge(
  "ai_bot_respond_time",
  "Time for AI Bot to respond",
  labelnames=["request_type"],
)
ai_bot_requests_total = counter(
  "ai_bot_requests_total",
  "Total AI bot model requests",
  labelnames=["workflow_name"],
)
ai_bot_input_tokens_total = counter(
  "ai_bot_input_tokens_total",
  "Total AI bot input tokens",
  labelnames=["workflow_name"],
)
ai_bot_output_tokens_total = counter(
  "ai_bot_output_tokens_total",
  "Total AI bot output tokens",
  labelnames=["workflow_name"],
)
ai_bot_cached_input_tokens_total = counter(
  "ai_bot_cached_input_tokens_total",
  "Total AI bot cached input tokens",
  labelnames=["workflow_name"],
)
ai_bot_request_cost_total = counter(
  "ai_bot_request_cost_total",
  "Total AI bot request cost by currency",
  labelnames=["workflow_name", "currency"],
)


def _is_memory_consolidation_workflow(workflow_name: str) -> bool:
  return workflow_name in ("MemoryConsolidation", "Memory Consolidation")


def is_send_event_accepted(output: Any) -> bool:
  """Return True only when SendEventToolServer accepted (published or queued) a send."""
  if not isinstance(output, str):
    return False
  return (
    output.startswith("Event ")
    and "not published" not in output
    and (" published" in output or " queued" in output)
  )


class OpenAIBot(AiBot):
  @dataclass
  class BotCache:
    previous_events: list[StreamEvent] | None = None

  @dataclass(frozen=True)
  class RunState:
    context: StreamContext
    params: Config.Modules.AiBot.Params
    workflow_name: str
    tracing: Config.Modules.AiBot.Tracing
    context_encoder: EventsEncoder
    memory_store: MemoryStore

  @override
  @logger.catch(reraise=True)
  async def run(
    self,
    bus: EventBus,
    request: AiBotRequest,
  ) -> AiBotResponse:
    with ai_bot_respond_time.labels(
      request_type=request.params.agent_name
    ).time():
      return await self._run(bus, bus.context, request)

  async def _run(
    self,
    bus: EventBus,
    context: StreamContext,
    request: AiBotRequest,
  ) -> AiBotResponse:
    state = self._build_run_state(context, request)
    previous_events = await self._load_previous_events(state)
    send_guard = {"claimed": False}
    tools, mcp_servers = await self._resolve_tools(bus, state.params, send_guard=send_guard)

    try:
      await self._connect_mcp_servers(mcp_servers)

      client = self._build_openai_client(state)
      memory = await self._prefetch_memory(state, request)
      session = await self._load_session(bus, state)
      agent = self._build_agent(state, request, client, tools, mcp_servers)
      encoder_kwargs = self._build_encoder_kwargs(state, request)
      events = self._collect_context_events(state)
      inputs = self._encode_inputs(
        state,
        request,
        events,
        previous_events,
        encoder_kwargs,
        memory=memory if session is None else None,
      )
      # self._apply_input_cache_policy(state, inputs)
      result = await self._run_agent(
        state,
        agent,
        inputs,
        session,
        memory=memory if session is not None else None,
      )
      await self._store_previous_events(bus, state, events, result)

      response = AiBotResponse(output=result.final_output)
      self._schedule_memory_save(state, result)
      if _is_memory_consolidation_workflow(state.workflow_name):
        logger.info(
          f"Response from AI Bot ({state.workflow_name}): "
          f"{type(result.final_output).__name__}"
        )
      else:
        logger.info(f"Response from AI Bot: {response}")
      return response
    finally:
      await self._cleanup_mcp_servers(mcp_servers)

  def _build_run_state(
    self,
    context: StreamContext,
    request: AiBotRequest,
  ) -> RunState:
    return self.RunState(
      context=context,
      params=request.params,
      workflow_name=request.params.workflow_name,
      tracing=context.config.modules.ai_bot.tracing,
      context_encoder=context.config.modules.context_encoder.impl,
      memory_store=context.config.modules.memory.impl,
    )

  async def _load_previous_events(
    self,
    state: RunState,
  ) -> list[StreamEvent] | None:
    if not state.params.features.session.enabled:
      return None

    async with state.context.cache.get(
      self.BotCache,
      default=lambda: self.BotCache(),
      workflow_name=state.workflow_name,
    ) as cache:
      return cache.previous_events

  async def _resolve_tools(
    self,
    bus: EventBus,
    params: Config.Modules.AiBot.Params,
    send_guard: dict[str, bool] | None = None,
  ) -> tuple[list[Tool], list[MCPServer]]:
    tools: list[Tool] = []
    mcp_servers: list[MCPServer] = []

    for server in self._iter_tool_servers(params):
      resolved_tool = await self._tool_server_to_tool(bus, server, send_guard=send_guard)
      if isinstance(resolved_tool, Tool):
        tools.append(resolved_tool)
      elif isinstance(resolved_tool, MCPServer):
        mcp_servers.append(resolved_tool)

    return tools, mcp_servers

  async def _connect_mcp_servers(self, mcp_servers: list[MCPServer]) -> None:
    for mcp_server in mcp_servers:
      with logger.catch():
        await mcp_server.connect()
        logger.info(f"Connected to MCP server {mcp_server.name}")

  def _build_openai_client(self, state: RunState) -> AsyncOpenAI:
    async def log_request(request: Request) -> None:
      await self._log_request(request, state.workflow_name)

    async def log_response(response: Response) -> None:
      await self._log_response(response, state.workflow_name)

    return AsyncOpenAI(
      api_key=state.params.api_key,
      base_url=state.params.base_url,
      http_client=AsyncClient(
        event_hooks={
          "request": [log_request],
          "response": [log_response],
        }
      ),
    )

  async def _prefetch_memory(
    self,
    state: RunState,
    request: AiBotRequest,
  ) -> MemoryContextPacket:
    prefetch = state.params.features.memory.prefetch
    if not prefetch.enabled or not request.instructions:
      return MemoryContextPacket()

    offset_raw = prefetch.context_offset
    offset = -offset_raw if offset_raw > 0 else None
    events = list(state.context.event_queue)[
      -(prefetch.context_limit + offset_raw):offset
    ]

    author: str | None = (
      request.user_id.strip().lstrip("@")
      if request.user_id and request.user_id.strip()
      else None
    )
    author_lower = author.lower() if author else None
    priority_mentions: dict[str, str] = {}
    fallback_mentions: dict[str, str] = {}
    author_query_parts: list[str] = []
    other_query_parts: list[str] = []

    def add_mention(raw_name: str | None, *, priority: bool) -> None:
      if not raw_name:
        return
      clean = raw_name.strip().lstrip("@")
      low = clean.lower()
      if (
        not clean
        or low == "isskkra"
        or low in _SERVICE_BOTS
        or (author_lower is not None and low == author_lower)
      ):
        return
      (priority_mentions if priority else fallback_mentions).setdefault(low, clean)

    ordered_events: list[StreamEvent] = []
    seen_event_keys: set[Any] = set()
    for ev in [state.context.event, *reversed(events)]:
      if ev is None:
        continue
      ev_key = ev.event_id or id(ev)
      if ev_key in seen_event_keys:
        continue
      seen_event_keys.add(ev_key)
      ordered_events.append(ev)

    for ev in ordered_events:
      if ev.__metadata__.is_system or ev.options.ai_generated:
        continue
      msg = ev.as_message()
      if msg is not None:
        lower_author = msg.author.strip().lower()
        if lower_author in _SERVICE_BOTS or lower_author == "isskkra":
          continue
        if author is None:
          author = msg.author.strip().lstrip("@")
          author_lower = author.lower()
        is_target_author = lower_author == author_lower
        if not is_target_author:
          add_mention(msg.author, priority=False)
        replies_to = getattr(ev, "replies_to", None)
        if replies_to is not None and getattr(replies_to, "author", None):
          add_mention(replies_to.author, priority=is_target_author)
        for m in _MENTION_RE.findall(msg.message):
          add_mention(m, priority=is_target_author)
        target_list = author_query_parts if is_target_author else other_query_parts
        if msg.message not in target_list:
          target_list.append(msg.message)
      else:
        text_val = getattr(ev, "text", None)
        if isinstance(text_val, str) and text_val.strip():
          cleaned_text = text_val.strip()
          if cleaned_text not in other_query_parts:
            other_query_parts.append(cleaned_text)

    merged_mentions = dict(priority_mentions)
    for low, clean in fallback_mentions.items():
      merged_mentions.setdefault(low, clean)
    mentioned = list(merged_mentions.values())[:4]
    query_parts = [*author_query_parts, *other_query_parts]
    clean_query = " ".join(query_parts[:4]).strip()

    try:
      packet = await state.memory_store.build_context_packet(
        state.context,
        author=author,
        mentioned_names=mentioned,
        query=clean_query,
        recall_limit=state.params.features.memory.search_limit,
      )
      return packet
    except Exception as error:
      logger.error(f"Failed to fetch memory: {error}")
      return MemoryContextPacket()

  async def _load_session(
    self,
    bus: EventBus,
    state: RunState,
  ) -> SessionABC | None:
    if not state.params.features.session.enabled:
      return None

    return ContextSession(bus, filter=lambda e: self._filter_event(state.params.features, e))

    session_id = (
      state.params.features.session.session_id or state.params.workflow_name
    )
    session = await bus.context.config.modules.session_storage.impl.get(
      bus,
      session_id,
    )
    logger.info(f"Session: {session}")
    return session

  def _build_agent(
    self,
    state: RunState,
    request: AiBotRequest,
    client: AsyncOpenAI,
    tools: list[Tool],
    mcp_servers: list[MCPServer],
  ) -> Agent:
    has_tools = bool(tools or mcp_servers)
    reasoning_effort = state.params.settings.reasoning.effort
    return Agent(
      name=state.params.agent_name,
      instructions=state.params.system_prompt,
      output_type=request.response_type,
      model=OpenAIChatCompletionsModel(
        model=state.params.model,
        openai_client=client,
      ),
      model_settings=ModelSettings(
        max_tokens=state.params.settings.max_tokens,
        extra_body=state.params.extra_body,
        tool_choice="auto" if has_tools else None,
        temperature=state.params.settings.temperature,
        reasoning=Reasoning(effort=reasoning_effort) if reasoning_effort is not None else None,
        top_p=state.params.settings.top_p,
        extra_args=self._build_model_extra_args(state),
      ),
      tools=tools,
      mcp_servers=mcp_servers,
      tool_use_behavior=self._tool_use_behavior,
    )

  def _build_encoder_kwargs(
    self,
    state: RunState,
    request: AiBotRequest,
  ) -> dict[str, str]:
    kwargs: dict[str, str] = {}

    if request.instructions and not isinstance(request.instructions, list):
      kwargs["instructions"] = request.instructions

    return kwargs

  def _memory_to_transient_items(
    self,
    state: RunState,
    memory: MemoryContextPacket | None,
  ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not state.params.features.memory.prefetch.enabled or memory is None:
      return [], []
    stable_items: list[dict[str, Any]] = []
    dynamic_items: list[dict[str, Any]] = []
    stable_block = memory.format_stable_block()
    if stable_block:
      stable_items.append(
        Message(role="user", content=[TextContent(text=stable_block)]).model_dump()
      )
    dynamic_block = memory.format_dynamic_block()
    if dynamic_block:
      dynamic_items.append(
        Message(role="user", content=[TextContent(text=dynamic_block)]).model_dump()
      )
    return stable_items, dynamic_items

  def _collect_context_events(self, state: RunState) -> list[StreamEvent]:
    if not state.params.features.context.enabled:
      return []
    events = list(state.context.event_queue)
    context_limit = state.params.features.context.limit
    if context_limit > 0:
      return events[-context_limit:]
    return events

  def _encode_inputs(
    self,
    state: RunState,
    request: AiBotRequest,
    events: list[StreamEvent],
    previous_events: list[StreamEvent] | None,
    encoder_kwargs: dict[str, str],
    memory: MemoryContextPacket | None = None,
  ) -> list[Message | TResponseInputItem]:
    logger.info(f"Events: {list(map(lambda e: e.options, events))}")
    filtered_inputs = list(filter(lambda e: self._filter_event(state.params.features, e), events))
    inputs: list[Message | TResponseInputItem] = list(
      map(lambda e: e.options.extras[AiBot], filtered_inputs)
    )
    stable_items, dynamic_items = self._memory_to_transient_items(state, memory)
    tail_kwargs = state.context_encoder.encode(
      [],
      include_fitler=None,
      previous_events=previous_events,
      **encoder_kwargs,
    )
    inputs = [*stable_items, *inputs, *dynamic_items, *tail_kwargs]

    if isinstance(request.instructions, list):
      return inputs + request.instructions

    return inputs

  def _apply_input_cache_policy(
    self,
    state: RunState,
    inputs: list[Message],
  ) -> None:
    if not state.params.settings.cache.enabled:
      return

    policy = state.params.settings.cache.policy
    # -2 because skipping instructions and kwargs
    for index in range(0, len(inputs) - 2, policy.cache_every_event):
      message = inputs[index]
      message.content[-1].cache_control = BaseContent.CacheControl(
        type=state.params.settings.cache.type
      )

  async def _run_agent(
    self,
    state: RunState,
    agent: Agent,
    inputs: list[Message | TResponseInputItem],
    session: SessionABC | None,
    memory: MemoryContextPacket | None = None,
  ) -> RunResult:
    logger.debug(
      f"Running agent={state.params.agent_name} inputs={len(inputs)} "
      f"has_memory={bool(memory and not memory.is_empty())}"
    )
    stable_items, dynamic_items = self._memory_to_transient_items(state, memory)

    session_input_callback = None
    if session is not None and (stable_items or dynamic_items):
      def _inject_transient_memory(
        history: list[TResponseInputItem],
        new_input: list[TResponseInputItem],
      ) -> list[TResponseInputItem]:
        return [*stable_items, *history, *dynamic_items, *new_input]

      session_input_callback = _inject_transient_memory

    has_memory_surface = (
      state.params.features.memory.prefetch.enabled
      or any(
        getattr(t, "name", None) in ("knowledge_search", "knowledge_add")
        for t in (agent.tools or [])
      )
    )
    include_sensitive_data = (
      False if has_memory_surface else state.tracing.include_sensitive_data
    )

    try:
      return await Runner.run(
        starting_agent=agent,
        input=[model.model_dump() if isinstance(model, Message) else model for model in inputs],
        max_turns=state.params.features.max_tool_calls,
        run_config=RunConfig(
          tracing_disabled=not bool(state.tracing.api_key),
          tracing=TracingConfig(api_key=state.tracing.api_key),
          trace_include_sensitive_data=include_sensitive_data,
          workflow_name=state.params.workflow_name,
          session_input_callback=session_input_callback,
        ),
        session=session,
      )
    except Exception as error:
      logger.error(f"Runner error: {error}")
      raise

  async def _store_previous_events(
    self,
    bus: EventBus,
    state: RunState,
    events: list[StreamEvent],
    run_result: RunResult,
  ) -> None:
    if not state.params.features.session.enabled:
      return

    async with state.context.cache.get(
      self.BotCache,
      default=lambda: self.BotCache(),
      workflow_name=state.workflow_name,
    ) as cache:
      logger.info(f"Adding events to cache: {events}")
      cache.previous_events = events

  def _schedule_memory_save(self, state: RunState, result: Any) -> None:
    if not state.params.features.memory.save.enabled:
      return

    save_context = self._build_memory_save_context(state, result)
    if not save_context:
      return

    async def _run_save() -> None:
      try:
        await state.memory_store.add_from_messages(
          state.context,
          data="\n".join(str(x) for x in save_context),
        )
      except Exception:
        logger.exception("Background memory save failed")

    asyncio.create_task(_run_save())

  async def _cleanup_mcp_servers(self, mcp_servers: list[MCPServer]) -> None:
    for mcp_server in mcp_servers:
      with logger.catch():
        await mcp_server.cleanup()
        logger.info(f"Disconnected from MCP server {mcp_server.name}")

  def _tool_use_behavior(
    self,
    context: RunContextWrapper[Any],
    tool_results: list[FunctionToolResult],
  ) -> ToolsToFinalOutputResult:
    for res in tool_results:
      if getattr(res.tool, "name", None) == "send_event":
        out = str(res.output or "")
        if is_send_event_accepted(out):
          return ToolsToFinalOutputResult(is_final_output=True, final_output=out)
    return ToolsToFinalOutputResult(
      is_final_output=False,
      final_output=tool_results[-1].output,
    )

  def _filter_event(
    self,
    features: Config.Modules.AiBot.Params.Features,
    event: StreamEvent,
  ) -> bool:
    # Dropping events that are ai-generated but not an AiTurn
    # E.g. SendMessage, etc. Also drop transient sandbox completion events
    # (delivered exclusively via the dedicated tool-restricted handback turn).
    if event.options.ai_generated and not isinstance(event, AiBotEvent.AiTurn):
      return False
    if event.__metadata__.platform == "sandbox":
      return False

    if features.modality.text and isinstance(event.__metadata__.modality, Modality.Text):
      if features.modality.image and isinstance(
        event.__metadata__.modality.fallback_for,
        Modality.Image,
      ):
        return False
      if features.modality.audio and isinstance(
        event.__metadata__.modality.fallback_for,
        Modality.Audio,
      ):
        return False
      if features.modality.video and isinstance(
        event.__metadata__.modality.fallback_for,
        Modality.Video,
      ):
        return False
      return True
    if features.modality.image and isinstance(
      event.__metadata__.modality,
      Modality.Image,
    ):
      return True
    if features.modality.audio and isinstance(
      event.__metadata__.modality,
      Modality.Audio,
    ):
      return True
    # Uncomment when https://github.com/openai/openai-agents-python
    # implements video input.
    # if features.modality.video and isinstance(
    #   event.__metadata__.modality,
    #   Modality.Video,
    # ):
    #   return True
    return False

  async def _log_request(self, request: Request, workflow_name: str = "") -> None:
    if _is_memory_consolidation_workflow(workflow_name):
      logger.trace(
        f"OpenAI Request ({workflow_name}): {request.url} bytes={len(request.content)}"
      )
      return
    body = request.content.decode(errors="replace")
    body = re.sub(
      r"<(untrusted_(?:channel_memory|turn_memory|memory_search_result|sandbox_output))>.*?</\1>",
      r"<\1>[redacted]</\1>",
      body,
      flags=re.DOTALL,
    )
    message = f"""
    OpenAI Request:
    {request.url}
    {request.headers}

    {body}
    """
    logger.trace(message)

  async def _log_response(self, response: Response, workflow_name: str) -> None:
    await response.aread()
    if _is_memory_consolidation_workflow(workflow_name):
      logger.trace(
        f"OpenAI Response ({workflow_name}): {response.url} "
        f"status={response.status_code} bytes={len(response.content)}"
      )
    else:
      message = f"""
      OpenAI Response:
      {response.url}
      {response.headers}

      {response.content.decode(errors="replace")}
      """
      logger.trace(message)
    self._collect_metrics(response, workflow_name)

  def _collect_metrics(self, response: Response, workflow_name: str) -> None:
    try:
      payload = json.loads(response.content)
    except json.JSONDecodeError:
      return

    usage = payload.get("usage")
    if not isinstance(usage, dict):
      return

    ai_bot_requests_total.labels(workflow_name=workflow_name).inc()

    prompt_tokens = usage.get("prompt_tokens")
    if isinstance(prompt_tokens, int):
      ai_bot_input_tokens_total.labels(workflow_name=workflow_name).inc(
        prompt_tokens
      )

    completion_tokens = usage.get("completion_tokens")
    if isinstance(completion_tokens, int):
      ai_bot_output_tokens_total.labels(workflow_name=workflow_name).inc(
        completion_tokens
      )

    prompt_tokens_details = usage.get("prompt_tokens_details")
    if isinstance(prompt_tokens_details, dict):
      cached_tokens = prompt_tokens_details.get("cached_tokens")
      if isinstance(cached_tokens, int):
        ai_bot_cached_input_tokens_total.labels(workflow_name=workflow_name).inc(
          cached_tokens
        )

    cost = usage.get("cost")
    if isinstance(cost, int | float):
      ai_bot_request_cost_total.labels(
        workflow_name=workflow_name,
        currency="cost",
      ).inc(float(cost))

    cost_rub = usage.get("cost_rub")
    if isinstance(cost_rub, int | float):
      ai_bot_request_cost_total.labels(
        workflow_name=workflow_name,
        currency="cost_rub",
      ).inc(float(cost_rub))

  def _iter_tool_servers(
    self,
    params: Config.Modules.AiBot.Params,
  ) -> list[ToolServer]:
    remote_servers = [
      ToolServer(server_name)
      for server_name in params.features.mcp_servers
    ]
    return [*params.features.tools, *remote_servers]

  @logger.catch(reraise=True)
  async def _tool_server_to_tool(
    self,
    bus: EventBus,
    server: ToolServer,
    send_guard: dict[str, bool] | None = None,
  ) -> Tool | MCPServer:
    description = server.get_tool_description(bus)
    tool_filter = self._build_tool_filter(description)

    if description.tool_type == "func":
      return self._func_tool_server_to_tool(bus, server, description, send_guard=send_guard)
    if description.tool_type == "http":
      return self._build_http_mcp_server(description, tool_filter)
    if description.tool_type == "sse":
      return self._build_sse_mcp_server(description, tool_filter)
    return self._build_stdio_mcp_server(description, tool_filter)

  def _build_tool_filter(self, description: ToolDescription) -> Any:
    if description.allowed_tools is not None:
      return create_static_tool_filter(
        allowed_tool_names=description.allowed_tools
      )
    if description.denied_tools is not None:
      return create_static_tool_filter(
        blocked_tool_names=description.denied_tools
      )
    return None

  def _build_http_mcp_server(
    self,
    description: ToolDescription,
    tool_filter: Any,
  ) -> MCPServerStreamableHttp:
    return MCPServerStreamableHttp(
      name=description.name,
      params=self._build_remote_mcp_params(description),
      cache_tools_list=True,
      max_retry_attempts=3,
      tool_filter=tool_filter,
      message_handler=self._handle_mcp_message,
    )

  def _build_sse_mcp_server(
    self,
    description: ToolDescription,
    tool_filter: Any,
  ) -> MCPServerSse:
    return MCPServerSse(
      name=description.name,
      params=self._build_remote_mcp_params(description),
      cache_tools_list=True,
      tool_filter=tool_filter,
      max_retry_attempts=3,
      message_handler=self._handle_mcp_message,
    )

  def _build_stdio_mcp_server(
    self,
    description: ToolDescription,
    tool_filter: Any,
  ) -> MCPServerStdio:
    return MCPServerStdio(
      name=description.name,
      params={
        "command": description.command,
        "args": description.args or [],
      },
      tool_filter=tool_filter,
      cache_tools_list=True,
      max_retry_attempts=3,
      message_handler=self._handle_mcp_message,
    )

  def _func_tool_server_to_tool(
    self,
    context: EventBus,
    server: ToolServer,
    description: ToolDescription,
    send_guard: dict[str, bool] | None = None,
  ) -> Tool:
    tool_signature = signature(type(server).call_tool)
    params = list(tool_signature.parameters.values())[2:]

    async def wrapper(*args, **kwargs):
      try:
        wrapper_sig = wrapper.__signature__
        all_params = wrapper_sig.bind(*args, **kwargs)
        all_params.apply_defaults()
        bound_kwargs = all_params.arguments
        claimed_now = False
        if description.name == "send_event" and send_guard is not None:
          if send_guard.get("claimed", False):
            logger.warning("Blocked duplicate send_event call within the same agent turn")
            return "Already sent a message in this turn. Do not send another."
          send_guard["claimed"] = True
          claimed_now = True
        logger.info(
          f"Using tool {server}:{description.name} with params "
          f"{args}, {bound_kwargs}"
        )
        try:
          result = await server.call_tool(context, **bound_kwargs)
        except BaseException:
          if claimed_now and send_guard is not None:
            send_guard["claimed"] = False
          raise
        if claimed_now and send_guard is not None and not is_send_event_accepted(result):
          send_guard["claimed"] = False
        if not result:
          return "Nothing"
      except asyncio.CancelledError:
        raise
      except Exception:
        logger.exception(f"Tool {description.name} failed")
        raise

      if description.name in ("knowledge_search", "sandbox_status"):
        logger.info(
          f"Tool {description.name} returned {len(str(result))} chars"
        )
      else:
        logger.info(f"Tool {description.name} result: {result}")
      return result

    wrapper.__signature__ = tool_signature.replace(parameters=params)
    wrapper.__doc__ = (
      f"Name: {description.name}\n\nDescription: {description.description}"
    )
    return function_tool(
      wrapper,
      name_override=description.name,
      description_override=description.description,
      use_docstring_info=True,
      strict_mode=False,
    )

  def _build_model_extra_args(self, state: RunState) -> dict[str, int] | None:
    if state.params.settings.seed is None:
      return None
    return {"seed": state.params.settings.seed}

  def _build_memory_save_context(
    self,
    state: RunState,
    result: Any,
  ) -> list[str]:
    save_settings = state.params.features.memory.save
    content = result.input if isinstance(result.input, list) else []
    offset = save_settings.context_offset
    end = -offset if offset > 0 else None
    start = -(save_settings.context_limit + offset)
    relevant_content = content[start:end]

    save_context: list[str] = []
    for item in relevant_content:
      if not isinstance(item, dict):
        continue
      parts = item.get("content")
      text: str | None = None
      if isinstance(parts, list) and parts:
        last_part = parts[-1]
        if isinstance(last_part, dict) and isinstance(last_part.get("text"), str):
          text = last_part["text"].strip()
      elif isinstance(parts, str):
        text = parts.strip()
      if (
        text
        and "<untrusted_channel_memory>" not in text
        and "<untrusted_turn_memory>" not in text
        and "<untrusted_sandbox_output>" not in text
      ):
        save_context.append(text)

    if (
      isinstance(result.final_output, str)
      and result.final_output.strip()
      and not is_send_event_accepted(result.final_output)
    ):
      save_context.append(result.final_output.strip())
    return save_context

  def _build_remote_mcp_params(
    self,
    description: ToolDescription,
  ) -> dict[str, Any]:
    return {
      "url": description.url,
      "headers": description.headers,
      "timeout": description.timeout,
    }

  async def _handle_mcp_message(self, message: Any) -> None:
    logger.info(f"MCP message: {message}")
