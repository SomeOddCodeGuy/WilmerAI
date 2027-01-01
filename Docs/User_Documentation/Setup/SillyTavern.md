## **Connecting SillyTavern to WilmerAI (Outdated. These instructions may no longer match current versions.)**

> NOTE: These instructions reflect SillyTavern from summer 2024. I haven't verified them against current releases.

This guide provides comprehensive instructions for connecting SillyTavern to a running WilmerAI instance.

### **Prerequisites**

Before you begin, ensure you have successfully installed and are running both WilmerAI and SillyTavern according to
their respective setup instructions.

-----

### **Step 1: Choose a Connection Method**

WilmerAI offers two primary ways to connect from SillyTavern: **Text Completion** and **Chat Completion**. The Text
Completion method is recommended for full compatibility and proper parsing of instructions.

#### **Text Completion (Recommended)**

This method requires a specific instruction template to function correctly.

1. In SillyTavern, navigate to the API Connections menu by clicking the **plug icon** at the top.

2. Select **Text Completion**.

3. You can connect using either the **OpenAI** or **Ollama** API format. Enter the WilmerAI server address into the
   appropriate field.

    * **Option A: OpenAI Compatible**
      Connect as `OpenAI Compatible v1/Completions`.

    * **Option B: Ollama**
      Connect as `Ollama api/generate`.

#### **Chat Completions (Not Recommended)**

If you choose to use the Chat Completion method, be aware that it may not be as reliable.

1. In the API Connections menu, select **Chat Completion**.

2. Connect using the **OpenAI** format.

3. After connecting, navigate to the preset settings (the "A" icon), expand the **Character Names Behavior** section,
   and set it to **Message Content**.

4. **Alternatively**, you can leave the SillyTavern setting and instead edit your WilmerAI user file to set
   `chatCompleteAddUserAssistant` to `true`. Do not enable both settings simultaneously, as it may confuse the AI.

-----

### **Step 2: Configure Instruction and Context Templates**

For **Text Completion**, open the formatting panel (the **"A" icon**) and enable Instruct mode. Configure
the sequences so that WilmerAI can identify each message by its prefix.

| Instruct field | Value |
| --- | --- |
| System sequence prefix | `[Beg_Sys]` |
| Input sequence | `[Beg_User]` |
| Output sequence and first output sequence | `[Beg_Assistant]` |
| System sequence suffix and last output sequence | Leave empty |

If you use a custom Context template, check that it preserves the prefixes. A formatted exchange should look like this.

```text
[Beg_Sys]Summarize project notes.[Beg_User]What did we decide?[Beg_Assistant]We chose the smaller prototype.
```

-----

### **Step 3: Adjust Global Settings**

These settings should be configured regardless of your chosen connection method.

1. **Context Length**: Click the **dials icon** (samplers) on the far left of the top bar. Find the `Context (tokens)`
   setting, check the **unlocked** checkbox, and drag the slider to its maximum value (e.g., 200,000+). WilmerAI manages
   the final context sent to the LLM, but it needs the full chat history from SillyTavern to do so effectively.
2. **Streaming**: On the same screen, ensure the **Stream** checkbox is enabled if you want to see the response
   generated in real-time.
3. **Instruct Mode Settings**: Go back to the **"A" icon** panel. Under "Instruct Mode," enable **Include Names** and
   **Force Groups and Personas**.

-----

### **Step 4: Enabling Conversation Memory**

WilmerAI's stateful memory system (including summaries and searchable vector memory) is triggered by a `[DiscussionId]`
tag in the prompt.

* To activate memory for a conversation, place a unique `[DiscussionId]` tag within the chat context. The **Author's
  Note** section is a good place for this.
* The content inside the tag serves as the unique identifier for the memory files. For example:
  `[DiscussionId]CharacterName_Conversation1[/DiscussionId]`.
* If you place the tag in a character's persona card, every conversation with that character will share the same memory.
* You can use SillyTavern's variables to create unique IDs easily. For instance:
  `[DiscussionId]{{char}}_2026-01-01[/DiscussionId]`.

WilmerAI will detect this tag, use it to manage memory for the current session, and remove it from the text before it is
sent to the LLM.