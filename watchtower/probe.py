"""Shared structural checks for the editor and the isolated HttpRunner process."""
import json
import re
import sys
import uuid
from contextlib import redirect_stdout
import yaml

CHECKS = {
    "eq": "equal", "equals": "equal", "equal": "equal",
    "ne": "not_equal", "not_equal": "not_equal",
    "gt": "greater_than", "greater_than": "greater_than",
    "lt": "less_than", "less_than": "less_than",
    "ge": "greater_or_equals", "greater_or_equals": "greater_or_equals",
    "le": "less_or_equals", "less_or_equals": "less_or_equals",
    "str_eq": "string_equals", "string_equals": "string_equals",
    "contains": "contains", "contained_by": "contained_by",
    "len_eq": "length_equal", "length_equal": "length_equal",
    "len_gt": "length_greater_than", "length_greater_than": "length_greater_than",
    "len_ge": "length_greater_or_equals", "length_greater_or_equals": "length_greater_or_equals",
    "len_lt": "length_less_than", "length_less_than": "length_less_than",
    "len_le": "length_less_or_equals", "length_less_or_equals": "length_less_or_equals",
    "startswith": "startswith", "endswith": "endswith",
    "regex_match": "regex_match", "type_match": "type_match",
}


UUID_CALL = re.compile(r"\$\{get_uuid\(\s*\)\}")
FUNCTION_CALL = re.compile(r"\$\{([a-zA-Z_]\w*)\(([^{}]*)\)\}")
BUILTIN_FUNCTIONS = {"gen_random_string", "get_timestamp", "get_current_date", "sleep"}


def prepare_values(value, *, generate=False):
    """Allow HttpRunner built-ins and generate UUIDs inside the probe process."""
    if isinstance(value, dict):
        return {k: prepare_values(v, generate=generate) for k, v in value.items()}
    if isinstance(value, list):
        return [prepare_values(v, generate=generate) for v in value]
    if isinstance(value, str) and "$" in value:
        for call in FUNCTION_CALL.finditer(value):
            if call.group(1) == "get_uuid" and call.group(2).strip():
                raise ValueError("get_uuid() 不接受参数")
        if generate:
            return UUID_CALL.sub(lambda _: str(uuid.uuid4()), value)
    return value


def check_case(text):
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 50000:
        raise ValueError("请填写 YAML 用例，最多 50000 个字符")
    try:
        # safe_load supports standard YAML anchors and aliases without executing Python tags.
        case = yaml.safe_load(text)
        prepare_values(case)
    except yaml.YAMLError as exc:
        pos = getattr(exc, "problem_mark", None)
        where = f"第 {pos.line + 1} 行，第 {pos.column + 1} 列" if pos else ""
        raise ValueError(f"YAML 格式错误 {where}") from None
    except RecursionError:
        raise ValueError("YAML 嵌套层级过多") from None

    def keys(obj, allowed, where):
        if not isinstance(obj, dict) or set(obj) - set(allowed.split()):
            raise ValueError(f"{where} 应是对象，支持字段 {allowed}")

    def named(obj, field, where):
        if not isinstance(obj.get(field), str) or not obj[field].strip():
            raise ValueError(f"{where} 缺少 {field}")

    keys(case, "config teststeps description parameters", "用例")
    cfg = case.get("config")
    keys(cfg, "name variables base_url label verify headers", "config")
    named(cfg, "name", "config")
    if not isinstance(cfg.get("variables", {}), dict) or not isinstance(cfg.get("base_url", ""), str):
        raise ValueError("请检查 config.variables 和 base_url")
    if not isinstance(cfg.get("headers", {}), dict):
        raise ValueError("config.headers 应为对象")
    if type(cfg.get("verify", True)) is not bool:
        raise ValueError("config.verify 应为 true 或 false")
    steps = case.get("teststeps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 25:
        raise ValueError("teststeps 应包含 1 到 25 个步骤")
    for i, step in enumerate(steps, 1):
        where = f"第 {i} 步"
        keys(step, "name request validate extract retry retry_interval variables parameters setup_hooks teardown_hooks", where)
        named(step, "name", where)
        req = step.get("request")
        keys(req, "method url params headers json data timeout cookies allow_redirects verify cert proxies auth files upload body multipart", where + " request")
        if "retry" in step and (type(step["retry"]) is not int or not 0 <= step["retry"] <= 10):
            raise ValueError(where + " retry 应为 0 至 10 次")
        if "retry_interval" in step and (type(step["retry_interval"]) not in (int, float) or not 0 <= step["retry_interval"] <= 300):
            raise ValueError(where + " retry_interval 应为 0 至 300 秒")
        named(req, "url", where)
        if str(req.get("method")).upper() not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
            raise ValueError(where + " HTTP 方法无效")
        for key in ("headers", "params"):
            if not isinstance(req.get(key, {}), dict):
                raise ValueError(where + " " + key + " 应为对象")
        if "variables" in step and not isinstance(step["variables"], dict):
            raise ValueError(where + " variables 应为对象")
        if "verify" in req and type(req["verify"]) is not bool:
            raise ValueError(where + " request.verify 应为 true 或 false")
        if not isinstance(step.get("extract", {}), dict):
            raise ValueError(where + " extract 应为对象")
        if "timeout" in req and (type(req["timeout"]) not in (int, float) or not 0 < req["timeout"] <= 300):
            raise ValueError(where + " timeout 应为 0 到 300 秒之间的正数")
        if not isinstance(step.get("validate"), list) or not step["validate"]:
            raise ValueError(where + " 需要至少一条断言")
        for assertion in step["validate"]:
            if not isinstance(assertion, dict) or len(assertion) != 1:
                raise ValueError(where + " 断言格式错误")
            op, args = next(iter(assertion.items()))
            if op == "exists":
                if not isinstance(args, list) or len(args) != 1 or not isinstance(args[0], str):
                    raise ValueError(where + " exists 写法为 exists: [body.token]")
            elif op == "not_exists":
                if not isinstance(args, list) or len(args) != 1 or not isinstance(args[0], str):
                    raise ValueError(where + " not_exists 写法为 not_exists: [body.error]")
            elif op not in CHECKS or not isinstance(args, list) or len(args) not in (2, 3):
                raise ValueError(where + " 不支持的断言格式或操作符 " + str(op))
            elif not hasattr(__import__("httprunner.step_request", fromlist=["StepRequestValidation"]).StepRequestValidation, "assert_" + CHECKS[op]):
                raise ValueError(where + " HttpRunner 不支持断言 " + str(op))
    return case


def response_path(expr):
    """Translate a JSON root only for selectors. Keep variables and expected values intact."""
    if expr == "$":
        return "body"
    if isinstance(expr, str) and expr.startswith(("$.", "$[")):
        return "body" + expr[1:]
    return expr


def step_label(index, name):
    # Use the original YAML name, never a name expanded with secret variables.
    name = " ".join(name.split())
    name = re.sub(r"(?i)https?://\S+", "[地址]", name)
    name = re.sub(r"(?i)(?:bearer\s+|(?:token|secret|password|authorization|cookie|密码|密钥)\s*[:=：]).*", "[已隐藏]", name)
    name = re.sub(r"\b\d{11,}\b|[\w-]{32,}", "[已隐藏]", name, flags=re.ASCII)
    return f"第 {index} 步 · {name[:80]}"


def safe_status(value):
    if value is None:
        return "空值或缺失"
    if type(value) is int and 100 <= value <= 599:
        return str(value)
    if isinstance(value, str) and value.upper() in {
            "UP", "DOWN", "OK", "FAILED", "ERROR", "SUCCESS", "UNKNOWN", "OUT_OF_SERVICE"}:
        return value
    return "[已隐藏]"


def assertion_reason(step, validators):
    # HttpRunner expands $variables in 'check' and includes full response bodies in exceptions.
    # Read only the original selector and allowlisted status values.
    failed = []
    for source, check in zip(step["validate"], validators.get("validate_extractor", [])):
        if check.get("check_result") != "fail":
            continue
        op, args = next(iter(source.items()))
        field = response_path(args[0])
        if not isinstance(field, str) or not re.fullmatch(r"(?:status_code|body|headers|cookies)(?:\.[\w-]+|\[\d+\])*|\$\w+", field):
            field = "表达式"
        detail = f"{field[:100]} {op}"
        if (field == "status_code" or field.endswith(".status")) and op not in ("exists", "not_exists"):
            detail += f" 实际 {safe_status(check.get('check_value'))}，预期 {safe_status(check.get('expect_value'))}"
        elif check.get("check_value") is None:
            detail += " 字段缺失或为空"
        failed.append(detail)
    return "断言失败：" + ("；".join(failed)[:450] or "请检查响应字段和预期值")


def request_reason(exc, timeout):
    from requests import exceptions as errors
    if isinstance(exc, errors.Timeout) or "timed out" in str(exc).lower():
        return f"请求超时（{timeout:g} 秒）"
    if isinstance(exc, errors.SSLError):
        return "TLS 握手或证书校验失败"
    if isinstance(exc, errors.ConnectionError):
        return "连接失败，请检查目标服务和网络"
    if isinstance(exc, (errors.InvalidURL, errors.InvalidSchema, errors.MissingSchema)):
        return "请求地址无效"
    return "HTTP 请求失败"


def execute(context):
    from loguru import logger
    from httprunner import HttpRunner, Config, RunRequest, Step
    from httprunner.client import HttpSession
    from httprunner.exceptions import ValidationFailure
    from httprunner.response import ResponseObject
    from requests import RequestException

    class ProbeSession(HttpSession):
        def request(self, method, url, **kwargs):
            # HttpRunner 4.3.5 replaces request.verify with config.verify before
            # calling the session. Restore the already-resolved per-step setting.
            if "verify" in context:
                kwargs["verify"] = context["verify"]
            try:
                response = super().request(method, url, **kwargs)
                # HttpRunner returns ApiResponse(status_code=0) for many transport errors.
                if getattr(response, "error", None):
                    raise response.error
                return response
            except RequestException as exc:
                context["reason"] = request_reason(exc, kwargs["timeout"])
                # HttpRunner's native retry loop retries ValidationFailure only.
                raise ValidationFailure(context["reason"]) from None

    class ProbeStep(Step):
        def __init__(self, validation, index, source, verify):
            super().__init__(validation)
            self.index, self.source, self.verify, self.attempt = index, source, verify, 0

        def run(self, runner):
            self.attempt += 1
            context.clear()
            context.update(
                failedStep=step_label(self.index, self.source["name"]),
                attempt=self.attempt,
                verify=self.verify,
            )
            try:
                return super().run(runner)
            except ValidationFailure:
                if not context.get("reason"):
                    context["reason"] = assertion_reason(self.source, runner.session.data.validators)
                raise

    logger.remove()
    original_response_getattr = ResponseObject.__getattr__
    def response_getattr_text(self, key):
        value = original_response_getattr(self, key)
        if key in ("body", "content") and isinstance(value, bytes):
            try:
                value = value.decode("utf-8")
                self.__dict__[key] = value
            except UnicodeDecodeError:
                pass
        return value
    ResponseObject.__getattr__ = response_getattr_text
    with open("health_check.yaml", encoding="utf8") as stream:
        case = prepare_values(check_case(stream.read()), generate=True)
    config = case["config"]
    default_timeout = 30.0
    runner = HttpRunner().with_session(ProbeSession())
    runner.config = Config(config["name"]).base_url(config.get("base_url","")).verify(config.get("verify", True)).variables(**config.get("variables",{}))
    runner.teststeps = []
    for index, step in enumerate(case["teststeps"], 1):
        context["failedStep"] = step_label(index, step["name"])
        req = step["request"]
        builder = RunRequest(step["name"])
        if step.get("variables"):
            builder = builder.with_variables(**step["variables"])
        if step.get("retry", 0):
            builder = builder.with_retry(step["retry"], step.get("retry_interval", 0))
        run = getattr(builder, req["method"].lower())(req["url"])
        run.set_timeout(float(req.get("timeout", default_timeout))).set_allow_redirects(bool(req.get("allow_redirects", False)))
        if "params" in req: run.with_params(**req["params"])
        if config.get("headers") or req.get("headers"):
            # Header names are case-insensitive in HTTP. Merge with step headers
            # taking precedence over common config headers.
            from requests.structures import CaseInsensitiveDict
            headers = CaseInsensitiveDict(config.get("headers", {}))
            headers.update(req.get("headers", {}))
            run.with_headers(**headers)
        if "cookies" in req: run.with_cookies(**req["cookies"])
        if "json" in req: run.with_json(req["json"])
        if "data" in req: run.with_data(req["data"])
        if "verify" in req: run.set_verify(bool(req["verify"]))
        if "upload" in req and isinstance(req["upload"], dict): run.upload(**req["upload"])
        if step.get("extract"):
            run = run.extract()
            for var,key in step["extract"].items():
                run.with_jmespath(response_path(key), var)
        validate = run.validate()
        for assertion in step["validate"]:
            ((op,args),) = assertion.items()
            args = [response_path(args[0]), *args[1:]]
            if op == "exists":
                validate.assert_not_equal(args[0], None)
            elif op == "not_exists":
                validate.assert_equal(args[0], None)
            else:
                getattr(validate, "assert_" + CHECKS[op])(*args)
        runner.teststeps.append(ProbeStep(validate, index, step, req.get("verify", config.get("verify", True))))
    context.clear()
    runner.test_start()
    if not runner.get_summary().success:
        raise AssertionError()
    return {"testOutput": f"通过全部步骤 {len(runner.teststeps)}"}


if __name__ == "__main__":
    context = {}
    try:
        # Only a structured result crosses the child process boundary.
        with redirect_stdout(sys.stderr):
            report = execute(context)
    except Exception as exc:
        error_type = type(exc).__name__
        reason = context.get("reason") or {
            "VariableNotFound": "引用的变量未定义，请检查上一步的提取结果",
            "FunctionNotFound": "用例引用了未注册的函数",
            "ParseError": "响应字段路径格式错误",
            "ParamsError": "请求参数或响应字段无效",
        }.get(error_type, f"执行失败（{error_type}）")
        if context.get("attempt", 1) > 1:
            reason = f"已重试 {context['attempt'] - 1} 次，{reason}"
        step = context.get("failedStep", "")
        report = {"failedStep": step, "error": reason, "testOutput": f"{step} · {reason}" if step else reason}
    print(json.dumps(report, ensure_ascii=False))
    sys.exit(int("error" in report))
