# WilmerAI

*"What If Language Models Expertly Routed All Inference?"*

## DISCLAIMER:

> This is a personal project that is still under development. The purpose of the project is to solve problems I
> personally have while working with LLMs locally. It has been put on GitHub
> as a way to share with like-minded developers who may find value in the work for their own research or
> personal LLM setup.
>
> The software is provided as-is, without warranty of any kind. Any operator of a system utilizing WilmerAI
> is responsible to follow all laws and regulatory responsibilities for their region.
>
> This project and any expressed views, methodologies, etc., found within are the result of contributions by the
> maintainer and any contributors in their free time and on their personal hardware, and should not reflect upon
> any of their employers.
>
> [The maintainer of this project, SomeOddCodeGuy, is not doing any Contract, Freelance, or Collaboration
> work.](https://github.com/SomeOddCodeGuy#disclaimer)

---

## What is WilmerAI?

WilmerAI is a personal research project originally built to solve the problem of advanced semantic prompt routing and
complex task orchestration. It was started specifically from the need for a router that could understand the full
context of a conversation, rather than just the most recent message, back during a time when there were no options
available to solve that problem.

This project sits in the middle of an LLM inference engine and whatever frontend you are using (chat app, agentic
harness, etc). It exposes an API that your frontend can connect to, and can connect to LLM inference APIs on the backend.
Your frontend sends a prompt, the prompt runs through the Wilmer workflows that you design, using the LLM endpoints
that you specify, and a result comes back out.

Wilmer itself isn't an autonomous agent or a chat app. It's a workflow and routing app that the maintainer
built to solve some fairly niche problems he kept running into with his own local LLM setup. While you can certainly have an
LLM decide which path to take in a workflow, you're the one who laid out those paths, decided when to ask it, and decided
what happened on that path.

You can pretty much narrow down the goals of Wilmer to the following areas:
* A user-authored workflow app, to allow a user to define exactly what they wish to happen, with guardrails around it,
in a workflow that walks an LLM step by step to try to achieve that output. In a world of agentic programs where LLMs
determine what comes next, this is a niche solution to try to manufacture much closer results to how you would accomplish
things, while still getting the value of LLMs and their non-deterministic capabilities
* A semantic router that will trigger the workflows that you specify, leveraging the power of LLMs to understand human
speech and contextual meaning.
* A router that isn't limited just to the most recent message; Wilmer's router accepts custom workflows to determine
the routes, allowing for complex logic to decide which route to take
* Mid-workflow decision trees by leveraging that routing
* In workflow tool nodes- called when you specify, doing what you specify, and only leveraging the LLM for
what you need it to parse or output

Wilmer is more of a research app than a productivity app. The maintainer uses Wilmer with everything in his local inference
setup, but a lot of that work is focused around a continual question of "How can I make this better?" Whether improving
outputs, creating stronger memory, improving the quality of very small model LLMs for those with weaker computer systems, etc,
Wilmer's main goal for the past 3 years has been to assist the maintainer in *learning*.

While anyone is welcome to use Wilmer, including in professional settings, please keep in mind that the target audience for
this project is the home user tinkering with LLMs, much like myself. I make a reasonable effort to keep things working, but this
is a personal research project that I work on in my free time. Bugs, breaking changes, experimental features and the occasional
idea that sounded a lot better in my head than it turned out to be are all things you should expect.

At its core, Wilmer's design philosophy is a willingness to sacrifice speed and token efficiency in pursuit of quality.
If I have one model think through a problem and a second model write the answer, I'll generally use more tokens and wait
longer than if I'd just asked the second model directly. Sometimes the result is worth it. Sometimes it isn't.

That's one reason I like experimenting with local, self-hosted LLMs. If you're paying by the token, those extra calls can
add up.

---

## Why Make WilmerAI?

Wilmer was kicked off in late 2023, during the Llama 2 era, to make maximum use of fine-tunes through routing.
If a single small open source LLM wasn't capable of competing with the proprietary monstrosities, then could a
series of specialist finetunes being hotloaded as needed do the trick? One for coding, one for language, one for
biology, math, etc etc. The goal was to try to maximize the quality you could get out of limited resources, at home.

The routers that existed at the time didn't handle semantic routing well; often categorizing was based on a single
word or the last message only; but sometimes a single word or message isn't enough to describe a category, and the last
message may have too much inferred speech or lack too much context to appropriately categorize on.

Almost immediately after Wilmer was started, it became apparent that just routing wasn't enough. When the LLMs were
forced to iterate on the same task over and over, the quality of their responses tended to improve (as long as the
prompt was well written). This meant that the optimal result wasn't routing just to have a single LLM one-shot the
response, but rather sending the prompt to something more complex. At the time, agents were nowhere near what they
are today, so workflows seemed like the logical answer.

That's how Wilmer ended up focused on workflows. If you know how you'd tackle a problem, you can lay out those
steps yourself and decide where a model should choose between paths. You can put your own experience to work
in the design of the workflow and have several LLMs work together on a single solution. Which is why, even in
today's agent heavy world, a niche workflow app like Wilmer still has value.

Since Wilmer's release, many other semantic routers have appeared. Many are likely faster, and far better
suited to professional work. With that said- Wilmer is still my daily driver, and I have plenty of
ideas that I still hope to try with it one day.

---

## Working with Workflows

I've included these workflows as examples. Some are copies of my own workflows. I encourage you to use them as a
reference when building your own. Before running one, take a look at what it does, including which services it calls
and what files it writes.

When you send a `[DiscussionId]` tag, some of the example workflows save files for that discussion. Once you're done
with the discussion, remember to clean up those files as needed.

### Configure Tool Use in Workflows

The below shows Open WebUI connected to 2 instances of Wilmer (recorded before multi-user support was added; a single
instance can now serve multiple users). The first instance just hits Mistral Small 3 24b directly, and then the second
instance makes a call to the [Offline Wikipedia API](https://github.com/SomeOddCodeGuy/OfflineWikipediaTextApi) before
making the call to the same model.

![No-RAG vs RAG](Doc_Resources/Media/Gifs/Search-Gif.gif)
*Click the image to play gif if it doesn't start automatically*

### Iterative LLM Calls To Improve Performance

A zero-shot to an LLM may not give great results, but follow-up questions will often improve them. If you
regularly perform
[the same follow-up questions when doing tasks like software development](https://www.someoddcodeguy.dev/my-personal-guide-for-developing-software-with-ai-assistance/),
creating a workflow to automate those steps can have great results.

Results depend on the model, prompts, and task.

### Distributed LLMs

With workflows, you can have as many LLMs available to work together in a single call as you have computers to support.
For example, if you have old machines lying around that can run 3-8b models? You can put them to use as worker LLMs in
various nodes. The more LLM APIs that you have available to you, either on your own home hardware or via proprietary
APIs, the more your workflow network can do. A single prompt to Wilmer could reach out to 5+ computers,
including proprietary APIs, depending on how you build your workflow.

## Some (Not So Pretty) Pictures to Help People Visualize What It Can Do

#### Example of How Routing Might Be Used

![Prompt Routing Example](Doc_Resources/Media/Images/Wilmer-Categorization-Workflow-Example.png)

#### Example of a UX Workflow Where A User Asks for a Website

![Oversimplified Example Coding Workflow](Doc_Resources/Media/Images/Wilmer-Simple-Coding-Workflow-Example.jpg)

## Key Features

* **Advanced Contextual Routing**
  The primary function of WilmerAI. It directs user requests using context-aware logic. This is handled
  by two mechanisms:
    * **Prompt Routing**: At the start of a conversation, it analyzes the user's prompt to select the most appropriate
      specialized workflow (e.g., "Coding," "Factual," "Creative").
    * **In-Workflow Routing**: During a workflow, it provides conditional "if/then" logic, allowing a process to
      dynamically choose its next step based on the output of a previous node.

  Routing decisions can use the **entire conversation history**, subject to the workflow's configured context limits.

---

* **Core: Node-Based Workflow Engine**
  The foundation that powers the routing and all other logic. WilmerAI processes requests using workflows, which are
  JSON files that define a sequence of steps (nodes). Each node performs a specific task, and its output can be passed
  as input to the next, enabling complex, chained-thought processes.

---

* **Multi-LLM & Multi-Tool Orchestration**
  Each node in a workflow can connect to a completely different LLM endpoint or execute a tool. This allows you to
  orchestrate the best model for each part of a task. For example, using a small, fast local model for summarization
  and a large cloud model for the final reasoning, all within a single workflow.

---

* **Modular & Reusable Workflows**
  You can build self-contained workflows for common tasks (like searching a database or summarizing text) and then
  reuse them as a single node in larger workflows.

---

* **Configurable State and Memory**
  WilmerAI provides configurable memory mechanisms for maintaining context across requests, including chronological
  summaries, rolling summaries, searchable vector storage and structured state documents. These mechanisms can
  support use cases such as project management, document research and tracking fictional game state.

---

* **Adaptable API Gateway**
  WilmerAI's "front door." It exposes OpenAI- and Ollama-compatible API endpoints, allowing you to connect your existing
  front-end applications and tools without modification.

---

* **Tool Calling & Structured Output**
  Wilmer can pass a model's tool requests back to the frontend. The frontend decides whether to run a tool and
  send back its result. The shared General and Task workflows put recent results in the prompt alongside the
  conversation. Custom workflows can also pass the latest exchange in native format with `appendNativeToolExchange`.
  On backends with constrained decoding (llama.cpp, Ollama, LM Studio, vLLM,
  OpenAI), demanded tool calls (`tool_choice` forced or `required`) use the supported backend constraint mechanism.
  LLM nodes can request a JSON Schema through `structuredOutputFile` for routing, extraction, or classification;
  support and enforcement depend on the backend. See
  `Docs/User_Documentation/Core_Features/Tool_Calling_And_Structured_Output.md`.

---

* **Flexible Backend Connectors**
  WilmerAI's "back door." It connects to various LLM backends (OpenAI, Ollama, KoboldCpp) using a simple
  configuration system of **Endpoints** (the address), **API Types** (the schema/driver), and **Presets** (the
  generation parameters).

---

- **Workflow-configured MCP:** An authored `MCPToolCall` node invokes a specific tool on a configured MCP server.
  For model-selected tools, use the tool integration in your frontend or harness.
  See the [MCP configuration guide](Docs/User_Documentation/Core_Features/MCP_Support.md). (A big thank you to
  iSevenDays for contributing Wilmer's original MCP implementation and getting us started down the path of
  MCP support.)

---

- **Privacy First Development:** I use Wilmer myself, and I care about where my conversations go. My goal is for
  Wilmer to make only the connections you expect from the endpoints, tools and workflows you configure.

---

#### Privacy Check (2026-12-31)

For my own edification, I've sometimes asked the coding agent I was working with to do an end-to-end check
after a big set of changes. I wanted to catch any unexpected outbound calls or data leaks that might have gotten
introduced, either in my own code or through a library. It's not as good as a formal code audit, but it
gives me peace of mind. I've included the results of the check here.

This informal check was performed using Codex (GPT-6.3 Astra), most recently on 2026-12-31.
It looks for outbound network calls, telemetry, or other privacy-relevant behavior. The results listed
below were generated for my own personal use and were shared for transparency; **they are not a
guarantee**.

If privacy matters to your deployment, please run your own analysis before using WilmerAI.

Below is the latest privacy check output:

----

The source review covered application code, shipped Python helpers,
server entry points and launchers. Offline tests provided additional evidence about request isolation, logging and
storage boundaries. It does not certify external services, dependency internals or live network behavior.

The table below describes the outbound connections available in this release.

| Outbound boundary | Trigger, destination and data |
| --- | --- |
| LLM and embedding transports | Configured workflow and memory operations send prompts, images, tools, schemas or memory text to configured endpoints. Explicitly configured backups may receive a failed primary request. |
| Offline wiki tools | Enabled workflow features send queries to configured services with loopback defaults. Retrieval inside those services is outside this inventory. |
| WebFetch | An explicit node sends its configured URL, method, body and headers through Requests or selected system curl. Proxies and optional destination guards are operator-controlled; TLS verification defaults on. |
| WebPageFetch | An explicit page node retrieves its configured URL and, by default, robots.txt at that origin. Page and robots.txt requests can follow redirects when enabled. |
| CurlCommand | A trusted workflow node launches system curl with configured arguments. Operator-selected options can intentionally access files or services. |
| MCPToolCall | An explicit node selects its configured stdio process, SSE service or streamable HTTP service and sends tool arguments and configured headers/environment. |
| WilmerProxy | Explicit proxy mode relays allowed model requests to configured upstreams using the chosen authentication/header policy. |
| Embedding backfill | An operator-run script sends selected memory text to its supplied embedding URL. The server does not run it automatically. |
| Launcher setup | Operator-started shell/batch launchers can install requirements with pip and its configured registries. Installation traffic is separate from application requests. |

No telemetry, analytics, automatic update service or unrelated runtime download was identified in the reviewed
application code. No hardcoded public-internet request destinations were identified in the reviewed runtime code.
Editable endpoint examples do include OpenAI and Anthropic provider URLs; using those configurations can send
requests to those providers.

Runtime requests originate from configured services, user-selected URLs, or explicitly enabled workflow features.
Redirects can derive subsequent request destinations. WebPageFetch starts robots.txt requests at the selected page's
origin; both page and robots.txt responses may lead to other destinations when redirects are enabled.

In the offline Middleware import checks performed for this review, no network access, subprocess creation, or
runtime writes were observed. No live endpoint or packet-capture test was used for this inventory.

The reviewed built-in HTTP code did not add personal contact information or a project-specific User-Agent.
Operator-configured headers, proxy credentials, tool environments and custom scripts can affect what is sent.
Requests-based tools may also use environment-provided proxy or authentication settings; WebPageFetch and
WilmerProxy disable those ambient settings. Application-level destination checks are not a substitute for
network-level enforcement where required. WilmerProxy's model allowlist is not client authentication and does
not hide model names inside upstream responses.

**Storage and diagnostics**

- An API key selects a key-scoped discussion directory independently of encryption. Custom workflow file paths
  must use that directory scope to share its isolation.
- With `encryptUsingApiKey` enabled and a key supplied, supported discussion JSON and built-in state documents
  use Fernet encryption on writes. Preserve the original API key and workflow selection to read encrypted files;
  disabling encryption does not decrypt them. Existing plaintext is not encrypted merely by reading it, and
  backups can retain earlier plaintext.
- Custom text remains plaintext. SQLite vector memory contains readable text, metadata and embeddings; workflow
  lock databases can contain discussion identifiers. These databases are not encrypted by this feature.
- Configuration files can contain plaintext operator credentials and require separate protection.
- The default server log level is ERROR and file logging is off. With redaction disabled, logs may include
  prompts, model responses, tool payloads or other request content. Some content is logged at INFO as well as DEBUG.
- Waitress can buffer large requests and responses in temporary files. The optional curl transport for WebFetch
  also uses temporary files for headers and request bodies. Turning off logging does not disable this buffering.
- Built-in request redaction activates through `redactLogOutput`, or through `encryptUsingApiKey` when a key is
  supplied. The reviewed paths apply that policy to request diagnostics, including errors and cleanup logging.
  Offline tests covered redacted and unredacted requests; they do not establish that every possible path is covered.
- Custom Python must use the logging helpers itself. Independent third-party loggers, startup print messages and
  external services are outside this request-redaction policy.

**Dependencies and extension boundaries**

Runtime and test dependencies are pinned in requirements.txt and requirements-test.txt. Some installed versions
differed from those pins during the offline checks. These tests do not audit third-party code.

Handler discovery imports packaged code, and LLM handlers use a fixed factory. PythonModule nodes execute selected
Python with process privileges and are not sandboxed. HTTP image URLs are forwarded to the configured provider rather
than fetched by this application. Author-controlled file paths, SQL and subprocess options are trusted configuration.

This is an AI-assisted source review, not a formal third-party audit or privacy guarantee. Operators should assess
their configured services, scripts, credentials and storage independently.

----

> While I do not have the tools to make a 100% guarantee claim there is not a third party
> library doing something I'm not expecting, I wanted to make a point
> that this is something that is important to me. I highly recommend, if you have
> any concerns, that you run your own analysis of the codebase and app. Please open an issue
> if you ever find anything that I've missed.

## User Documentation

User Documentation can be found by going to [/Docs/User_Documentation/](Docs/User_Documentation/README.md)

## Developer Documentation

Helpful developer docs can be found in [/Docs/Developer_Docs/](Docs/Developer_Docs/README.md)

## Setup

To use **all features, including `WebPageFetch`**, use **Python 3.13.14 or a later 3.13 patch**, or
**3.14.5 or a later 3.14 patch**. Existing installations that do not use `WebPageFetch` are expected to continue
working on **3.11.10 or a later 3.11 patch**, or **3.12.13 or a later 3.12 patch**.

Development uses **Python 3.14.6**, pinned in [`.python-version`](.python-version). That exact patch is not required
for end users. Complete dependency installations and the full suite have not yet been validated on Python 3.11
or 3.12.

### Guides

#### WilmerAI

Follow the [setup guide](Docs/User_Documentation/Setup/_Getting-Start_Wilmer-Api.md) to configure and start the API.

#### Wilmer with Open WebUI

[You can click here to find a written guide for setting up Wilmer with Open WebUI](Docs/User_Documentation/Setup/Open-WebUI.md)

#### Wilmer With SillyTavern

[You can click here to find a written guide for setting up Wilmer with SillyTavern](Docs/User_Documentation/Setup/SillyTavern.md).


---


## Wilmer API Endpoints

### How Do You Connect To Wilmer?

Wilmer exposes several different APIs on the front end, allowing you to connect most applications in the LLM space
to it.

Wilmer exposes the following APIs that other apps can connect to it with:

- OpenAI Compatible v1/completions (*requires [Wilmer Prompt Template](Public/Configs/PromptTemplates/wilmerai.json)*)
- OpenAI Compatible chat/completions
- Ollama Compatible api/generate (*requires [Wilmer Prompt Template](Public/Configs/PromptTemplates/wilmerai.json)*)
- Ollama Compatible api/chat

### What Wilmer Can Connect To

On the backend, Wilmer is capable to connecting to various APIs, where it will send its prompts to LLMs. Wilmer
currently is capable of connecting to the following API types:

- Claude API (Anthropic Messages API)
- OpenAI Compatible v1/completions
- OpenAI Compatible chat/completions
- Ollama Compatible api/generate
- Ollama Compatible api/chat
- KoboldCpp Compatible api/v1/generate (*non-streaming generate*)
- KoboldCpp Compatible /api/extra/generate/stream (*streaming generate*)

Wilmer supports both streaming and non-streaming connections, and has been tested using both Sillytavern
and Open WebUI.

## Maintainer's Note:

> I work on Wilmer in my free time as a volunteer. I love hearing how people use it, and I appreciate bug reports
> and suggestions. I can't promise ongoing support, a response, a fix, or another update. I have no set schedule
> and may stop working on it at any time.
>
> -Socg

## IMPORTANT:

> Please keep in mind that workflows, by their very nature, could make many calls to an API endpoint based on how you
> set them up. WilmerAI does not track token usage, does not report accurate token usage via its API, nor offer any
> viable way to monitor token usage. So if token usage tracking is important to you for cost reasons, please be sure to keep
> track of how many tokens you are using via any dashboard provided to you by your LLM APIs.
>
> Your LLM directly affects the quality of WilmerAI. This is an LLM driven project, where the flows and outputs are
> almost entirely dependent on the connected LLMs and their responses. If you connect Wilmer to a model that produces lower
> quality outputs, or if your presets or prompt template have flaws, then Wilmer's overall quality will be much lower
> quality as well.

---

## Contact

For bug reports, feature requests, or questions about Wilmer,
please open a [GitHub Issue](https://github.com/SomeOddCodeGuy/WilmerAI/issues).

---

## Third Party Libraries

WilmerAI imports several libraries within its requirements.txt, and imports the libraries via import statements; it does
not extend or modify the source of those libraries.

The libraries are:

* Flask : https://github.com/pallets/flask/
* requests: https://github.com/psf/requests/
* urllib3: https://github.com/urllib3/urllib3/
* jinja2: https://github.com/pallets/jinja
* pillow: https://github.com/python-pillow/Pillow
* eventlet: https://github.com/eventlet/eventlet
* waitress: https://github.com/Pylons/waitress
* cryptography: https://github.com/pyca/cryptography
* mcp: https://github.com/modelcontextprotocol/python-sdk
* PySocks: https://github.com/Anorov/PySocks

Further information on their licensing can be found within the README of the ThirdParty-Licenses folder, as well as the
full text of each license and their NOTICE files, if applicable, with relevant last updated dates for each.

## Wilmer License and Copyright

    WilmerAI
    Copyright (C) 2024-2026 Christopher Smith

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <https://www.gnu.org/licenses/>.
