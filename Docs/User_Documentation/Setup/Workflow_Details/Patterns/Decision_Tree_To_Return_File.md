# The Decision Tree to Return a File Pattern

> **Experimental file updates.** The update branch overwrites `document.md` in the discussion directory
> with model-generated plaintext. Start with a disposable file and keep an independent backup.

## The problem

You want a file (a document, a log, a snapshot) that stays current across a long conversation. Every turn it might
need an update, but two naive approaches both fail:

- **Rewrite it every turn.** A smaller model re-emitting the whole file will eventually drop something it wasn't asked
  to touch, and you pay the cost on turns where nothing changed.
- **Trust the model to remember.** The moment the relevant history scrolls out of the context window, it's gone.

The [decision tree](Decision_Tree.md) loads the current file and asks a model whether to update it.
The fallback returns the loaded text without rewriting the file.

## The shape

A small sub-workflow, called from a parent through a `CustomWorkflow` node, with three nodes:

1. **Load** the file with `GetCustomFile`.
2. **Decide** with a fast `Standard` node: given the recent messages and the current file, what does the file need?
   In the smallest version the closed set is just `YES` (something changed) or `NO`.
3. **Route** with `ConditionalCustomWorkflow`: each matching answer runs a child that edits and re-saves the file and
   returns it; everything else falls through to a default that returns the file untouched.

```
parent workflow
  └─ CustomWorkflow ─▶ Document tree (sub-workflow)
                        1. GetCustomFile        → the current file
                        2. Standard decider     → "YES" or "NO"
                        3. ConditionalCustomWorkflow
                             ├─ "YES"  ─▶ Update (sub-workflow): rewrite → save → return the file
                             └─ default ─▶ return the current file unchanged
```

The tree does not have to be binary. A decider that answers `ADD`, `EDIT`, or `NOTHING` can route to an appending
child and a surgically-editing child, with `NOTHING` falling through to the untouched file; each write strategy gets
its own one-job leaf (see the strategy table below).

## Why each piece is there

- **Only a matching answer starts an update.** `ConditionalCustomWorkflow` compares the answer with its
  branch keys case-insensitively. Unrecognized answers use the fallback. A mistaken `YES` still triggers a
  rewrite, and the model can omit details even in a short document.
- **The pass-through is a fallback, not a workflow.** Set `"UseDefaultContentInsteadOfWorkflow": "{agent1Output}"` on
  the `ConditionalCustomWorkflow` (where `{agent1Output}` is the loaded file). No second workflow file is needed for
  the "nothing changed" case.
- **Return the selected branch.** With no earlier `returnToUser` node, a child returns its last node's
  output. Place `ConditionalCustomWorkflow` last so the caller receives the branch result.
- **Check the save separately.** The update child returns the generated text. Its final `StaticResponse`
  ignores the save status. If later steps depend on persistence, check the status and read the file back.

## Skeleton

**`Document_Tree.json`**, the decider and the router:

```json
[
  {
    "title": "Load the document",
    "type": "GetCustomFile",
    "filepath": "{Discussion_Directory}/document.md",
    "delimiter": "",
    "customReturnDelimiter": "\n"
  },
  {
    "title": "Has anything changed?",
    "type": "Standard",
    "endpointName": "Worker-Endpoint",
    "preset": "Worker-Endpoint",
    "systemPrompt": "You maintain a document that records <what the document is>. Given the current document and the most recent messages, determine whether the recent messages changed anything the document should now reflect. Respond with YES if something changed, or NO if it did not. **ONLY respond with either YES or NO**.",
    "prompt": "Here is the document as it currently stands:\n\n<document>\n{agent1Output}\n</document>\n\nHere are the most recent messages:\n\n<recent_messages>\n{chat_user_prompt_last_ten}\n</recent_messages>\n\nHas anything the document should reflect changed? **ONLY respond with either YES or NO**.",
    "maxResponseSizeInTokens": 100,
    "addUserTurnTemplate": true,
    "returnToUser": false
  },
  {
    "title": "Update only if it changed",
    "type": "ConditionalCustomWorkflow",
    "conditionalKey": "{agent2Output}",
    "conditionalWorkflows": { "YES": "Document_Update" },
    "UseDefaultContentInsteadOfWorkflow": "{agent1Output}",
    "scoped_variables": [ "{agent1Output}", "{chat_user_prompt_last_ten}" ]
  }
]
```

**`Document_Update.json`** runs only on a `YES`; the two scoped values arrive as `{agent1Input}` (the current
document) and `{agent2Input}` (the recent messages):

```json
[
  {
    "title": "Rewrite the document",
    "type": "Standard",
    "endpointName": "Worker-Endpoint",
    "preset": "Worker-Endpoint",
    "systemPrompt": "You maintain a document that records <what the document is>. It has just been determined that the recent messages changed it. Produce the updated document, preserving everything the messages did not touch.",
    "prompt": "Here is the current document:\n\n<document>\n{agent1Input}\n</document>\n\nHere are the most recent messages, which changed it:\n\n<recent_messages>\n{agent2Input}\n</recent_messages>\n\nWrite the updated document. Respond with only the document itself.",
    "maxResponseSizeInTokens": 2000,
    "addUserTurnTemplate": true,
    "returnToUser": false
  },
  {
    "title": "Save the document",
    "type": "SaveCustomFile",
    "filepath": "{Discussion_Directory}/document.md",
    "content": "{agent1Output}",
    "mode": "overwrite"
  },
  {
    "title": "Return the document",
    "type": "StaticResponse",
    "content": "{agent1Output}"
  }
]
```

The parent calls it with a single node, and uses the returned document in a later node:

```json
{ "title": "Update and load the document", "type": "CustomWorkflow", "workflowName": "Document_Tree", "is_responder": false }
```

## Choosing how the update writes

The update child's job is fixed; only *how it writes* changes with the kind of file:

| The file is… | Update strategy | `SaveCustomFile` mode | Why |
|:---|:---|:---|:---|
| A bounded snapshot ("what's true now") | Re-render the whole thing | `overwrite` | A short snapshot is easier to review for omissions. |
| An append-only log of discrete entries | Write only the new entry | `append` | Appending keeps existing text. Check for duplicates before adding an entry. |
| A structured/sectioned living document | Re-render, preserving unaffected sections | `overwrite` | Check that the model retained the other sections. |
| A flat log needing edits to existing lines | Emit the exact target text and its replacement | `replace` / `remove` | Every occurrence is replaced or every matching line removed. Use distinctive text. See [SaveCustomFile](../Nodes/SaveCustomFile.md). |

With more than two branches, each strategy can be its own leaf: a decider that answers `ADD` / `EDIT` / `NOTHING`
routes to an append child, a replace child, or the pass-through, and no single prompt has to describe more than one
write discipline.

## Things to get right

- **Per-discussion isolation.** Use `{Discussion_Directory}` as the base for both the load and every save. It keeps the
  file with built-in discussion state and includes the optional API-key storage scope.
- **Sub-workflows are isolated.** A child cannot see the parent's `{agent#Output}` values. It *can* see the conversation
  (`{chat_user_prompt_*}`, `{chat_system_prompt}`), user-wide variables from the user config, `{Discussion_Id}`, and
  `{Discussion_Directory}`. Anything else must be passed via `scoped_variables`, arriving as `{agent1Input}`,
  `{agent2Input}`, and so on.
- **Keep bookkeeping off the final response.** The tree returns the file so a later node can use it, but if that file
  can grow, distill it with a worker step before handing it to the user-facing responder rather than injecting the
  whole thing.
- **The decider's base rate is a feature.** For a file that should change rarely, tell the decider outright that most
  turns change nothing and `NO` is expected. That single sentence is the main defense against a decider that finds a
  change in everything.
