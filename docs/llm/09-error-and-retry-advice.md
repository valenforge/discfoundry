# 09. Error Explanation and Retry Advice

## Error Explanation

The deterministic error classifier produces a normalized category. The LLM turns that category and selected evidence into a plain-language explanation.

The response should include:

- What likely happened
- Which operation failed
- What completed successfully
- Whether source data is safe
- Suggested next steps
- Whether retry is likely to help
- Whether another drive may help

## Retry Recommendation Allowlist

The model may recommend only predefined actions:

- `retry_same_title_same_drive`
- `retry_same_title_other_drive`
- `clean_disc_then_retry`
- `rescan_disc`
- `skip_title`
- `pause_and_review`
- `check_destination_mount`
- `free_working_space`
- `change_transcode_profile`
- `contact_user_for_manual_review`

## Prohibited Recommendations

- Shell commands generated from arbitrary context
- Firmware flashing
- Destructive filesystem operations
- Disabling security controls
- Deleting raw sources
- Overwriting published files

## Recommendation Validation

DiscFoundry verifies that:

- The action is valid for the current state
- Required resources exist
- The proposed drive is available
- The retry count has not exceeded policy
- The user must approve consequential actions
