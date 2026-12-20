---
title: Bitwig Agent documentation
hide:
  - navigation
  - toc
---

<div class="studio" markdown>

<div class="studio-copy" markdown>

# Bitwig Agent

Write a part, shape its sound and check the mix in Bitwig Studio. Use the command line or connect an MCP client to the same local controller.

[Check compatibility](start.md#supported-bitwig-versions){ .md-button .md-button--primary }
[Start here →](start.md#quickstart){ .md-button }

</div>

<div class="piano-roll" aria-hidden="true">
  <span></span><span></span><span></span><span></span>
</div>

</div>

## What would you like to do?

<div class="grid cards" markdown>

-   :lucide-piano: **Arrange a part**

    Move from a Launcher idea to a timeline. Learn how track and clip references keep edits on target.

    [Work with clips →](usage.md#project-safety-and-clips)

-   :lucide-workflow: **Build a Grid patch**

    Look up a module, connect it and inspect the result before listening.

    [Create a patch →](usage.md#apply-a-grid-patch-from-a-spec)

-   :lucide-sliders-horizontal: **Refine a mix**

    Adjust a parameter by its displayed value or lower a passage with automation.

    [Explore recipes →](recipes.md)

</div>

## Check your connection

Open a disposable project and [enable the controller](start.md#quickstart). This read-only command asks Bitwig for the current session state.

```sh
bitwig-agent status
```

[Connection help](install.md#troubleshooting) · [Set up MCP](start.md#3-connect-your-mcp-client) · [Read an edit result safely](usage.md#target-safely-then-read-the-outcome)

## Look up a task

[See what has been tested](capabilities.md) · [Find a method](reference/index.md) · [Browse all guides](guides.md)
