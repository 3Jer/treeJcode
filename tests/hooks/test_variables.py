import json
import shlex


def test_variables(tmp_path):
    from treejcode.hooks.models import HookContext
    from treejcode.hooks.variables import build_hook_env, expand_template, extract_file_path

    message = 'hi; "a" $(pwd) $FILE_PATH \\\r\n'
    ctx = HookContext(
        "post_tool_use",
        tmp_path,
        "session",
        "plan",
        tool_name="WriteFile",
        tool_args={"z": True, "path": "$ERROR.txt", "arg": {"x": 2}},
        message=message,
        error="err",
        tool_result="中" * 20000,
    )
    assert expand_template("$EVENT $TOOL_NAME $FILE_PATH $ERROR $CWD $SESSION_ID", ctx) == (
        f"post_tool_use WriteFile $ERROR.txt err {tmp_path} session"
    )
    assert expand_template("$TOOL_ARGS.arg.x/$TOOL_ARGS.z/$TOOL_ARGS.missing", ctx) == "2/true/"
    assert expand_template("$MESSAGE $TOOL_RESULT", ctx) == message + " " + ctx.tool_result
    assert (
        expand_template("$ARGS_JSON", ctx) == '{"arg": {"x": 2}, "path": "$ERROR.txt", "z": true}'
    )
    assert shlex.split(expand_template("$MESSAGE $TOOL_ARGS.none", ctx, escape="shell")) == [
        message,
        "",
    ]
    assert json.loads('"' + expand_template("$MESSAGE", ctx, escape="json_string") + '"') == message
    assert expand_template("$MESSAGE", ctx, escape="header") == message[:-2]
    assert extract_file_path("x", {"path": "", "filepath": "other"}) == "other"
    env = build_hook_env(ctx)
    assert env["TREEJCODE_HOOK_MESSAGE"] == message
    assert env["TREEJCODE_HOOK_MODE"] == "plan"
    assert len(env["TREEJCODE_HOOK_TOOL_RESULT"].encode()) == 16383
