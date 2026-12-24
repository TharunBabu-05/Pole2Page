"""Test doubles: a fake DynamoDB, and helpers to build readings and contexts.

FakeDynamo checks each call against the real DynamoDB API model (botocore), rejects reserved words
and unused expression values the way the service does, and evaluates the condition and update
expressions that the store uses. It is not a full DynamoDB, only a strict enough one to run the
same scenarios against DynamoStore and MemoryStore.
"""

import re

import boto3
from botocore.validate import validate_parameters

from pole2page.config import Config
from pole2page.notify import ConsoleNotifier
from pole2page.sim import HEALTHY, START_MS, THING, build_payload
from pole2page.store import DynamoStore, MemoryStore
from pole2page.telemetry import parse_telemetry
from pole2page.topology import load_topology
from pole2page.triage import Context

RESERVED = {"STATUS", "TTL", "NAME", "DATA", "KEY", "STATE", "TIMESTAMP", "VALUE", "COUNT", "SIZE", "TYPE", "USER",
            "ROLE", "SET", "ADD", "DELETE", "REMOVE", "BETWEEN", "IN", "AND", "OR", "NOT", "ORDER", "GROUP", "OPEN",
            "CLOSE", "LEVEL", "SOURCE", "TOKEN", "TRIGGER", "ZONE", "HASH", "RANGE", "PARTITION", "SECOND"}

_MODEL = boto3.client("dynamodb", region_name="ap-south-1", aws_access_key_id="x", aws_secret_access_key="x")
_META = _MODEL.meta.service_model


class ConditionalCheckFailedException(Exception):
    pass


class ValidationException(Exception):
    pass


class _Exceptions:
    ConditionalCheckFailedException = ConditionalCheckFailedException


def _value(item: dict, name: str):
    attr = item.get(name)
    if attr is None:
        return None
    (kind, raw), = attr.items()
    return float(raw) if kind == "N" else raw


class FakeDynamo:
    exceptions = _Exceptions()

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict] = {}
        self.calls: list[tuple[str, dict]] = []

    # ------------------------------------------------------------------ plumbing
    def _check(self, op: str, params: dict) -> None:
        validate_parameters(params, _META.operation_model(op).input_shape)
        self.calls.append((op, params))

    @staticmethod
    def _tokens(expr: str, prefix: str) -> set[str]:
        return set(re.findall(rf"{re.escape(prefix)}[A-Za-z0-9_]+", expr))

    def _validate_expressions(self, params: dict, *names: str) -> None:
        text = " ".join(params.get(n, "") for n in names)
        for word in re.findall(r"(?<![:#\w])[A-Za-z_][A-Za-z0-9_]*", re.sub(r"\b(attribute_exists|attribute_not_exists)\b", "", text)):
            if word.upper() in RESERVED and word.upper() not in ("SET", "ADD", "DELETE", "REMOVE", "BETWEEN", "IN", "AND", "OR", "NOT"):
                raise ValidationException(f"reserved word used in an expression: {word}")
        used_values, used_names = self._tokens(text, ":"), self._tokens(text, "#")
        if set(params.get("ExpressionAttributeValues", {})) != used_values:
            raise ValidationException(f"values {sorted(set(params.get('ExpressionAttributeValues', {})) ^ used_values)} unused or missing")
        if set(params.get("ExpressionAttributeNames", {})) != used_names:
            raise ValidationException("names unused or missing")

    # ------------------------------------------------------------------ operations
    def put_item(self, **params):
        self._check("PutItem", params)
        item = params["Item"]
        self.items[(item["pk"]["S"], item["sk"]["S"])] = dict(item)
        return {}

    def get_item(self, **params):
        self._check("GetItem", params)
        key = params["Key"]
        item = self.items.get((key["pk"]["S"], key["sk"]["S"]))
        return {"Item": dict(item)} if item else {}

    def delete_item(self, **params):
        self._check("DeleteItem", params)
        key = params["Key"]
        self.items.pop((key["pk"]["S"], key["sk"]["S"]), None)
        return {}

    def query(self, **params):
        self._check("Query", params)
        self._validate_expressions(params, "KeyConditionExpression", "FilterExpression")
        match = re.fullmatch(r"pk = (:\w+)", params["KeyConditionExpression"].strip())
        assert match, "only 'pk = :value' key conditions are supported"
        pk = params["ExpressionAttributeValues"][match.group(1)]["S"]
        rows = sorted((v for (p, _), v in self.items.items() if p == pk), key=lambda i: i["sk"]["S"],
                      reverse=params.get("ScanIndexForward", True) is False)
        if "Limit" in params:
            rows = rows[: params["Limit"]]  # DynamoDB applies Limit before the filter
        if "FilterExpression" in params:
            rows = [r for r in rows if self._eval(params["FilterExpression"], r, params)]
        return {"Items": [dict(r) for r in rows]}

    def update_item(self, **params):
        self._check("UpdateItem", params)
        self._validate_expressions(params, "UpdateExpression", "ConditionExpression")
        key = (params["Key"]["pk"]["S"], params["Key"]["sk"]["S"])
        existing = self.items.get(key)
        if "ConditionExpression" in params and not self._eval(params["ConditionExpression"], existing or {}, params, exists=existing is not None):
            raise ConditionalCheckFailedException("The conditional request failed")
        item = dict(existing) if existing else {"pk": params["Key"]["pk"], "sk": params["Key"]["sk"]}
        self._apply(params["UpdateExpression"], item, params)
        self.items[key] = item
        if params.get("ReturnValues") == "UPDATED_NEW":
            return {"Attributes": {k: v for k, v in item.items() if k not in ("pk", "sk")}}
        return {}

    # ------------------------------------------------------------------ expressions
    @staticmethod
    def _name(token: str, params: dict) -> str:
        return params.get("ExpressionAttributeNames", {}).get(token, token)

    def _apply(self, expr: str, item: dict, params: dict) -> None:
        for clause, body in re.findall(r"\b(SET|ADD)\b\s+(.*?)(?=\s+\b(?:SET|ADD)\b\s|$)", expr.strip()):
            for part in body.split(","):
                if clause == "SET":
                    left, right = (p.strip() for p in part.split("="))
                    item[self._name(left, params)] = params["ExpressionAttributeValues"][right]
                else:
                    attr, val = part.split()
                    name = self._name(attr, params)
                    add = float(params["ExpressionAttributeValues"][val]["N"])
                    old = float(item[name]["N"]) if name in item else 0.0
                    item[name] = {"N": str(int(old + add)) if (old + add).is_integer() else str(old + add)}

    def _eval(self, expr: str, item: dict, params: dict, exists: bool = True) -> bool:
        values = params.get("ExpressionAttributeValues", {})
        tokens = re.findall(r"\(|\)|,|<=|>=|<>|=|<|>|[A-Za-z_#:][A-Za-z0-9_#:]*", expr)
        pos = 0

        def peek():
            return tokens[pos] if pos < len(tokens) else None

        def take():
            nonlocal pos
            pos += 1
            return tokens[pos - 1]

        def operand(tok):
            if tok.startswith(":"):
                (kind, raw), = values[tok].items()
                return float(raw) if kind == "N" else raw
            return _value(item, self._name(tok, params))

        def parse_or():
            left = parse_and()
            while peek() and peek().upper() == "OR":
                take()
                right = parse_and()
                left = left or right
            return left

        def parse_and():
            left = parse_term()
            while peek() and peek().upper() == "AND":
                take()
                right = parse_term()
                left = left and right
            return left

        def parse_term():
            tok = take()
            if tok == "(":
                result = parse_or()
                assert take() == ")"
                return result
            if tok == "attribute_exists":
                assert take() == "("
                name = self._name(take(), params)
                assert take() == ")"
                return exists and (name in item or name in ("pk", "sk"))
            left = operand(tok)
            op = take()
            if op.upper() == "BETWEEN":
                low = operand(take())
                assert take().upper() == "AND"
                high = operand(take())
                return left is not None and low <= left <= high
            if op.upper() == "IN":
                assert take() == "("
                options = [operand(take())]
                while peek() == ",":
                    take()
                    options.append(operand(take()))
                assert take() == ")"
                return left in options
            right = operand(take())
            if left is None or right is None:
                return False
            return {"=": left == right, "<>": left != right, "<": left < right, ">": left > right,
                    "<=": left <= right, ">=": left >= right}[op]

        result = parse_or()
        assert pos == len(tokens), f"unparsed expression text: {tokens[pos:]}"
        return result


# --------------------------------------------------------------------------- helpers


def make_reading(seq: int = 1, overrides: dict | None = None, thing: str = THING):
    payload = build_payload(overrides or {}, seq)
    return parse_telemetry(payload, thing=thing, received_ms=START_MS + seq * 1000)


def make_context(kind: str = "memory", *, agent=None, config: Config | None = None, notifier=None) -> Context:
    store = MemoryStore() if kind == "memory" else DynamoStore(FakeDynamo(), "table")
    return Context(store, load_topology(), notifier or ConsoleNotifier(), config or Config(), agent)


__all__ = ["FakeDynamo", "make_reading", "make_context", "HEALTHY", "START_MS", "THING"]
