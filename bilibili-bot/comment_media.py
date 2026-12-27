"""Stock-first comment art planning with a real local krea2 function tool."""
import json
import re

from comment_expressions import CommentText, EXPRESSION_CATALOG, _asset_path
from local_krea2 import cached_catalog as krea_catalog, generate as krea_generate
from local_moss import cached_catalog as moss_catalog, generate as moss_generate

KREA2_TOOL = {
    "type": "function",
    "function": {
        "name": "krea2",
        "description": "本地Krea2内容配图。先选已有图，无合适图才调用。人物直接保留所选原画，只生成背景和独立道具。",
        "parameters": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "comment": {"type": "string", "description": "将实际发布的完整评论草稿，后续保持一致", "maxLength": 600},
                "prompt": {"type": "string", "description": "用英文描述右侧背景/独立道具，不写人物、不改脸和服装、不画文字。人物由原画合成保留", "maxLength": 900},
                "reason": {"type": "string", "description": "为什么所有现有图都不适合这条评论", "maxLength": 300},
                "reference_id": {"type": "string", "enum": list(EXPRESSION_CATALOG), "description": "选动作和表情最合适的原画作为人物，默认default"},
            },
            "required": ["comment", "prompt", "reason"],
        },
    },
}


def _decode(content):
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    result = json.loads(text)
    if not isinstance(result, dict) or not str(result.get("reply") or "").strip():
        raise ValueError("model did not return a comment")
    return result


def _normalize(text):
    return re.sub(r"\s+", "", str(text))


def illustrate_comment(client, model, reply, *, config=None):
    """Choose media for an existing character-engine reply without rewriting it."""
    if isinstance(reply, CommentText):
        return reply
    text = str(reply or '')
    if not text.strip():
        return CommentText(text)
    try:
        result, _, _ = complete_comment(client, model,
            '这是已经完成的B站回复。保留reply逐字不变，只为完整回复选择配图：' + text, config=config)
        if str(result['reply']) == text:
            return CommentText(text, result['reply'].media)
        print('[comment-media] existing reply changed; keeping original text without media')
    except Exception as exc:
        print('[comment-media] existing_reply_media_failed={}'.format(type(exc).__name__))
    return CommentText(text)


def complete_text(client, model, prompt, *, config=None, max_tokens=700):
    """One plain model completion; no image catalog, tools or generation."""
    config = config or {}
    extra = {}
    base = str(config.get("OR_BASE_URL") or "")
    if "127.0.0.1" in base or "localhost" in base:
        extra["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
    response = client.chat.completions.create(
        model=model, messages=[{"role": "user", "content": prompt}],
        max_tokens=max_tokens, **extra
    )
    usage = getattr(response, "usage", None)
    text = (response.choices[0].message.content or "").strip()
    return text, getattr(usage, "prompt_tokens", 0) or 0, getattr(usage, "completion_tokens", 0) or 0


def complete_comment(client, model, prompt, *, config=None, max_tokens=700, generator=None, allow_media=True):
    """Return the old JSON fields with a string-compatible media-bearing reply.

    Existing images require one model completion. A native krea2 tool call is
    executed once and its result is returned to the same model. Explicit JSON
    tool requests support gateways that reject the OpenAI tools parameter.
    """
    config = config or {}
    if not allow_media:
        text, in_tokens, out_tokens = complete_text(
            client, model, prompt, config=config, max_tokens=max_tokens
        )
        try:
            result = _decode(text)
        except (TypeError, ValueError):
            result = {"reply": text}
        if not isinstance(result, dict) or not str(result.get("reply") or "").strip():
            result = {"reply": text}
        result["reply"] = CommentText(str(result["reply"]).strip())
        return result, in_tokens, out_tokens
    generator = generator or moss_generate
    catalog = {key: {"description": value} for key, value in EXPRESSION_CATALOG.items() if _asset_path(key)}
    catalog.update(krea_catalog())
    catalog.update(moss_catalog())
    descriptions = "\n".join(key + ": " + item["description"] for key, item in catalog.items())
    instruction = (
        "\n\n【评论配图工具】先规划完整reply，再根据整条文字含义、语气和实际画面优先选择已有图。"
        "不要按单个关键词配图。普通态度/表情能用现有图表达时直接选图，不调用生图。"
        "如果缓存图对应的完整评论与你这条reply相同，必须直接复用该图，不重新生成。"
        "需要特定物体/事件画面而现有图不适合，才调用krea2；说明不适配原因。"
        "生图时先从原画选reference_id；人物直接保留该原画，只生成周围场景/独立道具，不重画人物，不改发型服装和手持物。"
        "最多生成一张，生成失败允许纯文字，不能强塞持扇默认图。"
        "最终输出JSON，保留先前要求的各字段，正文写在reply，另加image_id（已有图编号、工具返回编号或none）。"
        "此前直接输出评论的要求指reply内的文字，JSON本身不要用代码块包裹。"
        "如当前网关不支持原生工具调用，可在同一个JSON增加image_tool:"
        "{\"name\":\"krea2\",\"arguments\":{\"comment\":\"与reply完全一致\",\"prompt\":\"具体画面\",\"reason\":\"现有图为何不适合\"}}。"
        "调用工具后的reply必须保持与工具comment草稿一致。图片编号、路径、调用说明不写入reply。"
        "已有图片：\n" + descriptions
    )
    messages = [{"role": "user", "content": prompt + instruction}]
    extra = {}
    base = str(config.get("OR_BASE_URL") or "")
    if "127.0.0.1" in base or "localhost" in base:
        extra["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
    native = True
    generated = None
    draft = None
    attempted = False
    in_tokens = out_tokens = 0

    def run_tool(arguments):
        nonlocal attempted, generated, draft
        if attempted:
            return {"ok": False, "error": "one image per comment"}
        attempted = True
        if (not isinstance(arguments, dict) or not {'comment', 'prompt', 'reason'} <= set(arguments)
                or set(arguments) - {'comment', 'prompt', 'reason', 'reference_id'}):
            return {"ok": False, "error": "invalid tool arguments"}
        if not all(isinstance(arguments[k], str) and arguments[k].strip() for k in arguments):
            return {"ok": False, "error": "comment, prompt and no-match reason required"}
        if arguments.get('reference_id', 'default') not in EXPRESSION_CATALOG:
            return {'ok': False, 'error': 'unknown approved reference'}
        draft = arguments["comment"]
        for image_id, item in catalog.items():
            if image_id.startswith("generated-") and _normalize(item.get("comment", "")) == _normalize(draft):
                generated = {"image_id": image_id, "source": "generated-cache"}
                return {"ok": True, "image_id": image_id, "reused_existing": True}
        try:
            generated = generator(**arguments)
            if not re.fullmatch(r"generated-[a-f0-9]{24}", generated.get("image_id", "")):
                raise ValueError("invalid generated ID")
            return {"ok": True, "image_id": generated["image_id"]}
        except Exception as exc:
            generated = None
            # Do not expose API keys, filesystem paths or raw network exceptions.
            print("[comment-media] local_image_failed={}".format(type(exc).__name__))
            return {"ok": False, "error": "local Krea2 unavailable; use stock or none"}

    for turn in range(3):
        kwargs = dict(model=model, messages=messages, max_tokens=max(700, max_tokens), **extra)
        if native:
            kwargs.update(tools=[KREA2_TOOL], tool_choice="auto")
        try:
            response = client.chat.completions.create(**kwargs)
        except Exception as exc:
            if native and getattr(exc, "status_code", None) in (400, 422) and "tool" in str(exc).lower():
                native = False
                kwargs.pop("tools", None)
                kwargs.pop("tool_choice", None)
                response = client.chat.completions.create(**kwargs)
            else:
                raise
        usage = getattr(response, "usage", None)
        in_tokens += getattr(usage, "prompt_tokens", 0) or 0
        out_tokens += getattr(usage, "completion_tokens", 0) or 0
        message = response.choices[0].message
        calls = getattr(message, "tool_calls", None) or []
        if calls:
            records = [{"id": call.id, "type": "function", "function": {
                "name": call.function.name, "arguments": call.function.arguments}} for call in calls]
            messages.append({"role": "assistant", "content": message.content or "", "tool_calls": records})
            for call in calls:
                try:
                    arguments = json.loads(call.function.arguments)
                    result = run_tool(arguments) if call.function.name == "krea2" else {"ok": False, "error": "unknown tool"}
                except (ValueError, TypeError):
                    result = {"ok": False, "error": "invalid tool JSON"}
                messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)})
            continue

        result = _decode(message.content)
        reply = str(result["reply"]).strip()
        requested = result.pop("image_tool", None)
        existing_choice = result.get("image_id")
        stock_or_cache_selected = isinstance(existing_choice, str) and existing_choice in catalog
        if requested is not None and not attempted and not stock_or_cache_selected:
            if isinstance(requested, dict) and requested.get("name") == "krea2":
                args = requested.get("arguments")
                if isinstance(args, dict) and _normalize(args.get("comment", "")) == _normalize(reply):
                    tool_result = run_tool(args)
                    if tool_result.get("ok"):
                        result["image_id"] = tool_result["image_id"]
        image_id = result.get("image_id", "none")
        media = {}
        if attempted and generated is None:
            media = {}
        elif isinstance(image_id, str) and image_id in catalog:
            media = {"image_id": image_id, "source": "model-existing"}
        elif generated and image_id == generated["image_id"] and _normalize(draft) == _normalize(reply):
            media = {"image_id": image_id, "source": generated["source"]}
        result["reply"] = CommentText(reply, media)
        print("[comment-media] source={} image={} tool_called={}".format(
            media.get("source", "none"), media.get("image_id", "none"), attempted))
        return result, in_tokens, out_tokens
    raise RuntimeError("comment model did not finish after local tool result")
