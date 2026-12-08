@{
    # Style rules excluded for this repo. Everything else runs at Error/Warning.
    ExcludeRules = @(
        # scripts/*.ps1 are interactive CLI tools whose output is the UI; color
        # and status lines via Write-Host are deliberate, not pipeline output.
        'PSAvoidUsingWriteHost'

        # The scripts are one-shot user-invoked utilities (run by the launcher or
        # manually). There is no module API to add comment-based help to, and the
        # header comments already document behaviour and usage.
        'PSProvideCommentHelp'

        # Interactive utilities with no automation contract; -WhatIf/-Confirm
        # would add noise without protecting anything (no -Force style actions
        # outside explicit user invocation).
        'PSUseShouldProcessForStateChangingFunctions'
    )
}
