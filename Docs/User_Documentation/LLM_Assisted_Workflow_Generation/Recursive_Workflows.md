### **A Generic Framework for Recursive Workflows**

This document serves as a guide on how Recursive Workflows can be generated within WilmerAI. The steps and structure
given are an example of a working and functional recursive workflow. Recursive workflows are not limited to this
structure, can become more complex as necessary. But this guide can serve as a starting point to understanding exactly
how an existing recursive flow is set up.

----

A recursive workflow pattern in this system involves a "Core" workflow that calls itself repeatedly to process or refine
data over multiple passes. This pattern is ideal for tasks that require breaking a complex problem into smaller,
repeatable steps, such as iterative refinement, deep analysis, or multi-step tool use.

The pattern relies on three distinct workflows:

1. **Workflow A: The Main Orchestrator**
2. **Workflow B: The Recursive Core**
3. **Workflow C: The Final Processor**

#### **Visual Flow**

```
[Start] -> [A: Orchestrator] -> [B: Recursive Core] --(loops)--> [B: Recursive Core] --(exits)--> [C: Final Processor] -> [A: Orchestrator] -> [End]
```

> Choose the pass count and the work for each pass in the workflow. Keep model output in the
> accumulated results and use a separate numeric counter to control recursion.

-----

### **1. Workflow A: The Main Orchestrator**

This workflow's job is to initialize the process and handle the final result. It does not contain any looping logic
itself.

**Key Responsibilities:**

* Receives the initial input/problem statement from an external source.
* Initializes the state variables required for the loop.
* Makes the *first* call to the `Recursive Core` workflow.
* Receives the final, processed result from the recursive chain and returns it as the final output.

**Structure:**

* **Node 1: Initialize Counter**

    * **Type:** `StaticResponse`
    * **Purpose:** Sets the starting value for the iteration counter.
    * **Content:** `"0"`

* **Node 2: Initialize Accumulator**

    * **Type:** `StaticResponse`
    * **Purpose:** Creates a variable to hold the combined results from every loop.
    * **Content:** A placeholder string like `"Initial State"` or an empty string.

* **Node 3: Call the Recursive Core**

    * **Type:** `CustomWorkflow`
    * **Purpose:** To kick off the iterative process.
    * **`workflowName`:** The name of your `Recursive Core` workflow (Workflow B).
    * **`scoped_variables`:** This is critical. It passes the initial state to the loop.
      ```jsonc
      "scoped_variables": [
        "{chat_user_prompt_last_one}", // The original request
        "{agent1Output}",      // The initial counter (0)
        "{agent2Output}"       // The initial accumulator
      ]
      ```

* **Node 4: Return Final Result**

    * **Type:** `StaticResponse` (or similar output node)
    * **Purpose:** To return the final, synthesized output from the entire process.
    * **`returnToUser`:** `true`
    * **`content`:** `"{agent3Output}"`

-----

### **2. Workflow B: The Recursive Core**

This is the heart of the pattern. It performs one unit of work and then decides whether to call itself again or to exit
the loop.

**Key Responsibilities:**

* Receives the current state (problem, counter, accumulator).
* Checks if a stop condition has been met.
* Performs a single processing step.
* Updates the state variables (increments counter, appends to accumulator).
* Branches to either call itself again with the *new* state or calls the `Final Processor` workflow.

**Structure:**

* **Node 1: Perform One Unit of Work**

    * **Type:** `Standard` or `CustomWorkflow`
    * **Purpose:** Process the input in `{agent1Input}`. For example, select one of four report sections
      by the zero-based counter `{agent2Input}` and draft just that section.

* **Node 2: Increment Counter**

    * **Type:** `ArithmeticProcessor`
    * **`expression`:** `"{agent2Input} + 1"`

* **Node 3: Update Accumulator**

    * **Type:** `StringConcatenator`
    * **`strings`:** `["{agent3Input}", "{agent1Output}"]`
    * **`delimiter`:** `"\n\n---\n\n"`

* **Node 4: Check for Remaining Sections**

    * **Type:** `Conditional`
    * **`condition`:** `"{agent2Output} < 4"`

* **Node 5: The Recursive Branch**

    * **Type:** `ConditionalCustomWorkflow`
    * **`conditionalKey`:** `"{agent4Output}"`
    * **`conditionalWorkflows`:** Map `"TRUE"` to Workflow B and `"Default"` to Workflow C.
      The fourth pass increments the counter to four, so this branch exits without a fifth pass.
    * **`scoped_variables`:** Both workflows receive the updated state.
      ```jsonc
      "scoped_variables": [
        "{agent1Input}",  // Original request
        "{agent2Output}", // Incremented counter
        "{agent3Output}"  // Updated accumulator
      ]
      ```

-----

### **3. Workflow C: The Final Processor**

This workflow runs only once after the loop has finished. Its job is to perform a final cleanup, synthesis, or
formatting step.

**Key Responsibilities:**

* Receives the fully populated `accumulator` variable, which contains the results of all iterations.
* Performs a final processing step (e.g., uses an LLM to summarize all the findings into a coherent answer).
* Returns a single, clean output string.

**Structure:**

* **Node 1: Final Synthesis**
    * **Type:** `Standard`
    * **Purpose:** To process the raw, accumulated data into a final, polished response.
    * **`systemPrompt`:** Instructs an LLM on how to synthesize the input.
    * **`prompt`:** `Please synthesize the following multi-pass data into a final report:\n\n{agent3Input}`.
    * **`returnToUser`:** `true` (within the context of this sub-workflow).

> Important Note on Synthesis: While the best result from synthesis is passing as much history as possible between
> the loops, it is very important to be cognizant of context windows. This is especially true for coding tasks
>
> Code is very token heavy; it's not unheard of to imagine an LLM receiving 20,000+ tokens of code with a request. For
> many local LLMs, this is bordering on the edge of too many tokens to even use; passing the history
> of re-writes and edits would immediately break most local model context windows within 2-3 iterations.
> Even proprietary AI would start to suffer degradation after a few iterations.
>
> When determining what information to pass between loops, please take care to judge how much context one could
> reasonably assume would be involved with the overall request and response, and take care not to create a
> recursive workflow that would simply error out or degrade to uselessness in only a couple of loops.
