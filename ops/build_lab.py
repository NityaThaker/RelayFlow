"""Build an IAM-only bootstrap and a short-lived private CloudFormation lab."""

import ast
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "ops"
PREFIX = "relayflow-dev"
REGION = "ap-south-1"
FUNCTIONS = ["Ingest", "Dispatch", "Deliver", "Replay"]


def sub(text):
    return {"Fn::Sub": text}


def arn(service, path):
    region = "" if service == "iam" else REGION
    return sub(f"arn:aws:{service}:{region}:${{AWS::AccountId}}:{path}")


def allow(actions, resource, condition=None):
    result = {"Effect": "Allow", "Action": actions.split(), "Resource": resource}
    if condition:
        result["Condition"] = condition
    return result


def policy(statements):
    return {"Version": "2012-10-17", "Statement": statements}


def resource(kind, **properties):
    return {"Type": "AWS::" + kind, "Properties": properties}


def log_name(name):
    return f"/aws/lambda/{PREFIX}-{name}"


def access():
    table = "table/" + PREFIX
    queue = arn("sqs", PREFIX + "-queue")
    param = arn("ssm", "parameter/relayflow/relayflow-dev/shop/incoming")
    db = arn("dynamodb", table)
    read = "dynamodb:GetItem "
    write = read + "dynamodb:PutItem "
    stream = arn("dynamodb", table + "/stream/*")
    actions = {
        "Ingest": [allow(write, db), allow("ssm:GetParameter", param)],
        "Dispatch": [
            allow(read + "dynamodb:UpdateItem", db),
            allow("dynamodb:Query", arn("dynamodb", table + "/index/Due")),
            allow(
                "dynamodb:GetRecords dynamodb:GetShardIterator dynamodb:DescribeStream dynamodb:ListStreams",
                stream,
            ),
            allow("sqs:SendMessage", queue),
        ],
        "Deliver": [
            allow(write + "dynamodb:UpdateItem", db),
            allow("sqs:ReceiveMessage sqs:DeleteMessage sqs:GetQueueAttributes", queue),
        ],
        "Replay": [allow(write + "dynamodb:UpdateItem", db)],
    }
    roles = {}
    functions = []
    logs = []
    for name in FUNCTIONS:
        log = "log-group:" + log_name(name)
        logs.extend([arn("logs", log), arn("logs", log + ":*")])
        actions[name].append(
            allow("logs:CreateLogStream logs:PutLogEvents", arn("logs", log + ":*"))
        )
        roles[name + "Role"] = resource(
            "IAM::Role",
            RoleName=PREFIX + "-" + name,
            AssumeRolePolicyDocument=policy(
                [
                    {
                        "Effect": "Allow",
                        "Action": "sts:AssumeRole",
                        "Principal": {"Service": "lambda.amazonaws.com"},
                    }
                ]
            ),
            Policies=[
                {"PolicyName": "Runtime", "PolicyDocument": policy(actions[name])}
            ],
        )
        functions.append(arn("lambda", "function:" + PREFIX + "-" + name))
    via = {
        "ForAnyValue:StringEquals": {"aws:CalledVia": "cloudformation.amazonaws.com"}
    }
    statements = [
        allow(
            "cloudformation:CreateStack cloudformation:DeleteStack cloudformation:DescribeStackEvents cloudformation:ListStackResources",
            arn("cloudformation", "stack/relayflow-dev/*"),
        ),
        allow(
            "iam:PassRole",
            [{"Fn::GetAtt": [key, "Arn"]} for key in roles],
            {"StringEquals": {"iam:PassedToService": "lambda.amazonaws.com"}},
        ),
        allow(
            "lambda:CreateFunction lambda:GetFunction lambda:GetFunctionConfiguration lambda:DeleteFunction lambda:TagResource lambda:UntagResource lambda:ListTags",
            functions,
            via,
        ),
        allow("lambda:InvokeFunction", [functions[0], functions[3]]),
        allow(
            "lambda:CreateEventSourceMapping lambda:GetEventSourceMapping lambda:DeleteEventSourceMapping",
            "*",
            {
                **via,
                "ArnEquals": {"lambda:FunctionArn": functions[1:3]},
                "StringEquals": {"aws:RequestedRegion": REGION},
            },
        ),
        # During teardown Lambda can report Resource "*" after a mapping disappears.
        # Permit only the two missing-context operations through Mumbai CloudFormation.
        allow(
            "lambda:GetEventSourceMapping lambda:DeleteEventSourceMapping",
            "*",
            {
                **via,
                "Null": {"lambda:FunctionArn": "true"},
                "StringEquals": {"aws:RequestedRegion": REGION},
            },
        ),
        allow(
            "dynamodb:CreateTable dynamodb:DescribeTable dynamodb:DeleteTable dynamodb:DescribeTimeToLive dynamodb:UpdateTimeToLive dynamodb:TagResource dynamodb:ListTagsOfResource dynamodb:UntagResource dynamodb:DescribeContinuousBackups",
            db,
            via,
        ),
        allow("dynamodb:GetItem", db),
        allow(
            "dynamodb:PutItem",
            db,
            {
                "ForAllValues:StringEquals": {"dynamodb:LeadingKeys": ["tenant#shop"]},
                "Null": {"dynamodb:LeadingKeys": "false"},
            },
        ),
        allow(
            "sqs:CreateQueue sqs:DeleteQueue sqs:GetQueueUrl sqs:GetQueueAttributes sqs:SetQueueAttributes sqs:TagQueue sqs:UntagQueue sqs:ListQueueTags",
            [queue, arn("sqs", PREFIX + "-dlq")],
            via,
        ),
        allow(
            "logs:CreateLogGroup logs:DeleteLogGroup logs:PutRetentionPolicy logs:ListTagsForResource logs:TagResource logs:UntagResource logs:ListTagsLogGroup logs:TagLogGroup logs:UntagLogGroup",
            logs,
            via,
        ),
        allow(
            "logs:DescribeLogGroups",
            "*",
            {**via, "StringEquals": {"aws:RequestedRegion": REGION}},
        ),
        allow("ssm:PutParameter ssm:DeleteParameter", param),
    ]
    roles["DeveloperPolicy"] = resource(
        "IAM::ManagedPolicy", Users=["relayflow-dev"], PolicyDocument=policy(statements)
    )
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "RelayFlow private Mumbai lab - four Lambda roles and a developer policy only",
        "Resources": roles,
    }


def code(handler):
    # Include only dependencies reachable from the named entry point.
    tree = ast.parse((ROOT / "cloud/app.py").read_text())
    funcs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    needed = {handler}
    while True:
        more = {
            node.id
            for name in needed
            for node in ast.walk(funcs[name])
            if isinstance(node, ast.Name) and node.id in funcs
        }
        if more <= needed:
            break
        needed.update(more)
    tree.body = [
        n for n in tree.body if not isinstance(n, ast.FunctionDef) or n.name in needed
    ]
    if handler == "deliver":
        # This lab never sends tenant data off-account.
        index = tree.body.index(funcs["send"])
        tree.body[index] = ast.parse("""
def send(job,raw,now):
    if job['tenant']!='shop' or job['host']!='simulator.invalid':
        return 403
    if job['target']=='email':
        return 200
    if job['target']=='orders':
        return 503 if job['generation']==0 else 204
    return 400
""").body[0]
    return ast.unparse(tree) + "\n"


def private():
    source = yaml.load((ROOT / "template.yaml").read_text(), Loader=Source)["Resources"]
    items = {k: source[k] for k in ("Store", "Queue", "DeadLetters")}
    items["Store"]["Properties"]["TableName"] = PREFIX
    items["Queue"]["Properties"]["QueueName"] = PREFIX + "-queue"
    items["DeadLetters"]["Properties"]["QueueName"] = PREFIX + "-dlq"
    for name in FUNCTIONS:
        props = source[name]["Properties"]
        handler = props["Handler"].split(".")[1]
        env = {"TABLE": {"Ref": "Store"}, "PREFIX": "/relayflow/relayflow-dev"}
        if name == "Dispatch":
            env["QUEUE"] = {"Ref": "Queue"}
        items[name + "Logs"] = resource(
            "Logs::LogGroup", LogGroupName=log_name(name), RetentionInDays=1
        )
        items[name] = resource(
            "Lambda::Function",
            FunctionName=PREFIX + "-" + name,
            Runtime="python3.13",
            Handler="index." + handler,
            MemorySize=256,
            Timeout=15,
            Role=arn("iam", "role/" + PREFIX + "-" + name),
            Code={"ZipFile": code(handler)},
            Environment={"Variables": env},
        )
        items[name]["DependsOn"] = name + "Logs"
    for name, source_name, attr, event in [
        ("Dispatch", "Store", "StreamArn", "Changes"),
        ("Deliver", "Queue", "Arn", "Delivery"),
    ]:
        props = source[name]["Properties"]["Events"][event]["Properties"]
        props.pop("Stream" if name == "Dispatch" else "Queue")
        items[name + "Trigger"] = resource(
            "Lambda::EventSourceMapping",
            FunctionName={"Fn::GetAtt": [name, "Arn"]},
            EventSourceArn={"Fn::GetAtt": [source_name, attr]},
            **props,
        )
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "RelayFlow private test - IAM invocation and simulated destinations",
        "Resources": items,
    }


class Source(yaml.SafeLoader):
    pass


Source.add_constructor(
    "!GetAtt",
    lambda loader, node: {"Fn::GetAtt": loader.construct_scalar(node).split(".")},
)
Source.add_multi_constructor(
    "!", lambda loader, tag, node: loader.construct_scalar(node)
)


if __name__ == "__main__":
    for name, data in [("RelayFlowAccess", access()), ("PrivateLab", private())]:
        body = json.dumps(data, indent=2) + "\n"
        if len(body.encode()) > 51200:
            raise ValueError("CloudFormation inline size exceeded")
        (OUT / (name + ".json")).write_bytes(body.encode())
        print(name, len(body))
