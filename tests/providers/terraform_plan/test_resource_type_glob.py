from tirith.core.core import start_policy_evaluation_from_dict
from tirith.providers.common import ProviderError
from tirith.providers.terraform_plan import handler


def _change(resource_type, name, after, actions=("create",)):
    return {
        "address": f"{resource_type}.{name}",
        "type": resource_type,
        "name": name,
        "change": {"actions": list(actions), "before": None, "after": after},
    }


MIXED_PLAN = {
    "resource_changes": [
        _change("azurerm_resource_group", "tagged", {"tags": {"vaUCID": "1"}}),
        _change("azurerm_resource_group", "untagged", {"tags": None}),
        _change("azurerm_role_assignment", "reader", {"role_definition_name": "Reader"}),
        _change("aws_s3_bucket", "logs", {"tags": {"Owner": "x"}}),
        _change("null_resource", "example", {}),
    ]
}


def _types(outputs):
    return [item["meta"]["type"] for item in outputs if "meta" in item]


def _required_tag_policy(resource_type, **provider_args):
    return {
        "meta": {"version": "v1", "required_provider": "stackguardian/terraform_plan"},
        "evaluators": [
            {
                "id": "vaucid",
                "provider_args": {
                    "operation_type": "attribute",
                    "terraform_resource_type": resource_type,
                    "terraform_resource_attribute": "tags",
                    **provider_args,
                },
                "condition": {"type": "Contains", "value": "vaUCID", "error_tolerance": 2},
            }
        ],
        "eval_expression": "vaucid",
    }


def test_glob_selects_only_matching_types():
    outputs = handler.provide(
        {"operation_type": "attribute", "terraform_resource_type": "azurerm_*", "terraform_resource_attribute": "tags"},
        MIXED_PLAN,
    )
    addresses = [item["context"]["resource_address"] for item in outputs]
    assert addresses == [
        "azurerm_resource_group.tagged",
        "azurerm_resource_group.untagged",
        "azurerm_role_assignment.reader",
    ]


def test_glob_policy_fails_on_untagged_azure_resource_and_ignores_aws():
    result = start_policy_evaluation_from_dict(_required_tag_policy("azurerm_*"), MIXED_PLAN)
    assert result["final_result"] is False
    messages = [r["message"] for r in result["evaluators"][0]["result"]]
    assert not any("aws_s3_bucket" in message for message in messages)


def test_glob_policy_passes_when_all_azure_resources_are_tagged():
    plan = {
        "resource_changes": [
            _change("azurerm_resource_group", "tagged", {"tags": {"vaUCID": ""}}),
            _change("azurerm_role_assignment", "reader", {"role_definition_name": "Reader"}),
            _change("aws_s3_bucket", "logs", {"tags": {"Owner": "x"}}),
        ]
    }
    result = start_policy_evaluation_from_dict(_required_tag_policy("azurerm_*"), plan)
    assert result["final_result"] is True


def test_glob_with_no_matching_type_is_not_found():
    plan = {"resource_changes": [_change("aws_s3_bucket", "logs", {"tags": {}})]}
    outputs = handler.provide(
        {"operation_type": "attribute", "terraform_resource_type": "azurerm_*", "terraform_resource_attribute": "tags"},
        plan,
    )
    assert len(outputs) == 1
    assert isinstance(outputs[0]["value"], ProviderError)
    assert outputs[0]["value"].severity_value == 1
    assert outputs[0]["err"] == "resource_type: 'azurerm_*' is not found"


def test_exclude_accepts_globs_with_glob_pattern():
    outputs = handler.provide(
        {
            "operation_type": "attribute",
            "terraform_resource_type": "azurerm_*",
            "terraform_resource_attribute": "tags",
            "exclude_resource_types": ["azurerm_role_*"],
        },
        MIXED_PLAN,
    )
    assert "azurerm_role_assignment" not in [item["context"]["resource_type"] for item in outputs]


def test_exclude_applies_to_star():
    outputs = handler.provide(
        {"operation_type": "action", "terraform_resource_type": "*", "exclude_resource_types": ["aws_*", "null_*"]},
        MIXED_PLAN,
    )
    assert set(_types(outputs)) == {"azurerm_resource_group", "azurerm_role_assignment"}


def test_exact_type_ignores_exclude_list():
    outputs = handler.provide(
        {
            "operation_type": "action",
            "terraform_resource_type": "aws_s3_bucket",
            "exclude_resource_types": ["aws_s3_bucket"],
        },
        MIXED_PLAN,
    )
    assert _types(outputs) == ["aws_s3_bucket"]


def test_glob_action():
    outputs = handler.provide({"operation_type": "action", "terraform_resource_type": "azurerm_resource_*"}, MIXED_PLAN)
    assert _types(outputs) == ["azurerm_resource_group", "azurerm_resource_group"]


def test_glob_count():
    outputs = handler.provide({"operation_type": "count", "terraform_resource_type": "azurerm_*"}, MIXED_PLAN)
    assert outputs[0]["value"] == 3


def test_glob_is_case_sensitive():
    outputs = handler.provide({"operation_type": "count", "terraform_resource_type": "AZURERM_*"}, MIXED_PLAN)
    assert outputs[0]["value"] == 0


def _selected_addresses(resource_type, exclude_resource_types):
    outputs = handler.provide(
        {
            "operation_type": "attribute",
            "terraform_resource_type": resource_type,
            "terraform_resource_attribute": "tags",
            "exclude_resource_types": exclude_resource_types,
        },
        MIXED_PLAN,
    )
    return [item["context"]["resource_address"] for item in outputs if "context" in item]


def test_bare_string_exclude_is_one_type():
    # The policy builder saves a bare word as a string; it must not be read one character at a time.
    assert "azurerm_role_assignment.reader" not in _selected_addresses("*", "azurerm_role_assignment")
    assert _selected_addresses("azurerm_*", "azurerm_role_*") == [
        "azurerm_resource_group.tagged",
        "azurerm_resource_group.untagged",
    ]


def test_bare_string_exclude_policy_passes_with_star():
    plan = {
        "resource_changes": [
            _change("azurerm_resource_group", "tagged", {"tags": {"vaUCID": "1"}}),
            _change("azurerm_role_assignment", "reader", {"role_definition_name": "Reader"}),
        ]
    }
    policy = _required_tag_policy("*", exclude_resource_types="azurerm_role_assignment")
    policy["evaluators"][0]["condition"]["error_tolerance"] = 0
    assert start_policy_evaluation_from_dict(policy, plan)["final_result"] is True


def test_null_exclude_entries_are_ignored():
    assert _selected_addresses("azurerm_*", [None, "azurerm_role_assignment"]) == [
        "azurerm_resource_group.tagged",
        "azurerm_resource_group.untagged",
    ]


def test_null_exclude_list_excludes_nothing():
    assert len(_selected_addresses("*", None)) == 5


def test_null_resource_type_is_not_found():
    outputs = handler.provide(
        {"operation_type": "attribute", "terraform_resource_type": None, "terraform_resource_attribute": "tags"},
        MIXED_PLAN,
    )
    assert [item["value"].severity_value for item in outputs] == [1]


def test_bare_string_exclude_splits_on_commas_and_spaces():
    # `tirith ui` saves `a, b` as one string; on main the substring test excluded both types.
    assert _selected_addresses("*", "azurerm_role_assignment, null_resource") == [
        "azurerm_resource_group.tagged",
        "azurerm_resource_group.untagged",
        "aws_s3_bucket.logs",
    ]
    assert _selected_addresses("*", "azurerm_role_assignment null_resource") == _selected_addresses(
        "*", ["azurerm_role_assignment", "null_resource"]
    )


def test_bare_string_exclude_matches_whole_types_not_substrings():
    plan = {
        "resource_changes": [
            _change("aws_s3_bucket", "logs", {}),
            _change("aws_s3_bucket_policy", "logs", {}),
        ]
    }
    outputs = handler.provide(
        {
            "operation_type": "attribute",
            "terraform_resource_type": "*",
            "terraform_resource_attribute": "tags",
            "exclude_resource_types": "aws_s3_bucket_policy",
        },
        plan,
    )
    assert [item["context"]["resource_address"] for item in outputs if "context" in item] == ["aws_s3_bucket.logs"]


def test_glob_selects_deferred_data_source_reads():
    plan = {
        "resource_changes": [
            {**_change("azurerm_resource_group", "tagged", {"tags": {"vaUCID": "1"}}), "mode": "managed"},
            {**_change("azurerm_client_config", "current", {}, actions=("read",)), "mode": "data"},
        ]
    }
    plan["resource_changes"][1]["address"] = "data.azurerm_client_config.current"
    outputs = handler.provide(
        {"operation_type": "attribute", "terraform_resource_type": "azurerm_*", "terraform_resource_attribute": "tags"},
        plan,
    )
    assert [item["context"]["resource_address"] for item in outputs] == [
        "azurerm_resource_group.tagged",
        "data.azurerm_client_config.current",
    ]
