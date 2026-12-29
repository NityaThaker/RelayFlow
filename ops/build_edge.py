"""Separate, optional admin template for a short-lived public AWS trial."""

import json

from build_lab import OUT, allow, arn, policy, private, resource, sub

EXPORT = "RelayFlowTrialApi"
ALARM = "relayflow-dev-invalid-signature"


def access():
    # Admin owns the integration. No public stage exists until the runtime deploys.
    items = {
        "Endpoint": resource(
            "ApiGatewayV2::Api", Name="RelayFlowTrial", ProtocolType="HTTP"
        )
    }
    items["InvokeRole"] = resource(
        "IAM::Role",
        AssumeRolePolicyDocument=policy(
            [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": "apigateway.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                }
            ]
        ),
        Policies=[
            dict(
                PolicyName="InvokeIngest",
                PolicyDocument=policy(
                    [
                        allow(
                            "lambda:InvokeFunction",
                            arn("lambda", "function:relayflow-dev-Ingest"),
                        )
                    ]
                ),
            )
        ],
    )
    items["Ingress"] = resource(
        "ApiGatewayV2::Integration",
        ApiId={"Ref": "Endpoint"},
        IntegrationType="AWS_PROXY",
        IntegrationMethod="POST",
        PayloadFormatVersion="2.0",
        TimeoutInMillis=16000,
        CredentialsArn={"Fn::GetAtt": ["InvokeRole", "Arn"]},
        IntegrationUri=sub(
            "arn:aws:apigateway:ap-south-1:lambda:path/2015-03-31/functions/arn:aws:lambda:ap-south-1:${AWS::AccountId}:function:relayflow-dev-Ingest/invocations"
        ),
    )
    items["Hook"] = resource(
        "ApiGatewayV2::Route",
        ApiId={"Ref": "Endpoint"},
        RouteKey="POST /webhooks/{tenantId}",
        Target=sub("integrations/${Ingress}"),
    )
    via = {
        "ForAnyValue:StringEquals": {"aws:CalledVia": "cloudformation.amazonaws.com"}
    }
    base = "arn:aws:apigateway:ap-south-1::/apis/${Endpoint}/stages"
    alarm = arn("cloudwatch", "alarm:" + ALARM)
    items["TrialPolicy"] = resource(
        "IAM::ManagedPolicy",
        Users=["relayflow-dev"],
        PolicyDocument=policy(
            [
                # CreateStage checks the literal TagResource action when CloudFormation adds tags.
                allow(
                    "apigateway:POST apigateway:TagResource",
                    sub(base),
                    via,
                ),
                allow(
                    "apigateway:GET apigateway:DELETE apigateway:PATCH",
                    sub(base + "/trial"),
                    via,
                ),
                allow(
                    "cloudwatch:PutMetricAlarm cloudwatch:DeleteAlarms cloudwatch:TagResource cloudwatch:UntagResource cloudwatch:ListTagsForResource",
                    alarm,
                    via,
                ),
                allow("cloudwatch:DescribeAlarms", alarm),
            ]
        ),
    )
    # W3037 lacks the CreateStage tagging check. Pin the action list in test_edge.
    items["TrialPolicy"]["Metadata"] = {
        "cfn-lint": {"config": {"ignore_checks": ["W3037"]}}
    }
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "Mumbai only - one HTTP API without a stage, one route, Lambda invoke role, scoped trial policy",
        "Resources": items,
        "Outputs": {
            "ApiId": {"Value": {"Ref": "Endpoint"}, "Export": {"Name": EXPORT}}
        },
    }


def edge():
    lab = private()
    lab["Description"] = "Temporary GitHub webhook and HTTP 4xx monitoring trial"
    items = lab["Resources"]
    api = {"Fn::ImportValue": EXPORT}
    items["TrialStage"] = resource(
        "ApiGatewayV2::Stage",
        ApiId=api,
        StageName="trial",
        AutoDeploy=True,
        DefaultRouteSettings={"ThrottlingRateLimit": 2, "ThrottlingBurstLimit": 4},
    )
    items["TrialStage"]["DependsOn"] = ["Ingest", "DeliverTrigger", "DispatchTrigger"]
    items["InvalidRequestAlarm"] = resource(
        "CloudWatch::Alarm",
        AlarmName=ALARM,
        Namespace="AWS/ApiGateway",
        MetricName="4xx",
        Dimensions=[{"Name": "ApiId", "Value": api}],
        Statistic="Sum",
        Period=60,
        EvaluationPeriods=1,
        Threshold=1,
        ComparisonOperator="GreaterThanOrEqualToThreshold",
        TreatMissingData="notBreaching",
    )
    return lab


if __name__ == "__main__":
    for name, data in [("EdgeAccess", access()), ("EdgeLab", edge())]:
        (OUT / (name + ".json")).write_bytes(
            (json.dumps(data, indent=2) + "\n").encode()
        )
