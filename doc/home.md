---
title: Bitwig Agent documentation
hide:
  - navigation
  - toc
---

<div class="studio" markdown>

<div class="studio-copy" markdown>

# Bitwig Agent

Use the command line or an MCP client to write, arrange and mix in Bitwig Studio on **macOS, Linux and Windows**. Linux is maintained. Private features on Mac and Windows are best-effort for Bitwig Studio 6.1.10 only.

Bitwig Agent is an independent community project. It is not affiliated with or endorsed by Bitwig.

[Check compatibility](start.md#supported-bitwig-versions){ .md-button .md-button--primary }
[Start here →](start.md#quickstart){ .md-button }

</div>

<div class="piano-roll" aria-hidden="true">
  <span></span><span></span><span></span><span></span>
</div>

</div>

<section id="watch" aria-labelledby="watch-title">
  <h2 id="watch-title">Watch Signal Path</h2>
  <video controls playsinline preload="none" poster="signal-path-poster.jpg" src="signal-path.mp4" aria-labelledby="watch-title" aria-describedby="watch-summary"></video>
  <p id="watch-summary">This 30-second instrumental shows a 15-track arrangement in Bitwig Studio on Mac. Follow the signal through a Grid patch, automation and audio analysis with Bitwig Agent. <a href="signal-path.mp4">Open the MP4</a>.</p>
</section>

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
