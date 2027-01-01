### **Feature Guide: WilmerAI's Model Context Protocol (MCP) Integration**

The **MCP Integration** lets a WilmerAI workflow invoke tools exposed by Model Context Protocol servers. MCP is the
open protocol Anthropic published for connecting language models and agentic systems to external data sources and
actions; a growing ecosystem of MCP servers expose filesystems, databases, APIs, and other resources through a
standardized interface.

Use the `MCPToolCall` node to invoke one tool on a server in `Public/Configs/MCPServers/`.
The workflow determines when the node runs and configures its server, tool and arguments.
For model-selected tools, configure MCP in a compatible frontend or harness. That client manages execution,
tool visibility and any approval prompts it supports.

-----

### **Prerequisites and Setup**

Two pieces are required:

1. **The `mcp` Python package.** WilmerAI uses the official MCP Python SDK to talk to MCP servers. It is listed in
   `requirements.txt` and is installed automatically when you install Wilmer's dependencies. If you assembled your
   environment manually, use the version pinned in `requirements.txt`.

2. **One or more MCP servers** that you intend to call. These can be:
    * A local subprocess (the `stdio` transport), for example a Node-based MCP server installed via `npx`.
    * A remote HTTP server speaking `sse` (Server-Sent Events) or `streamable_http` (the newer streamable HTTP
      transport).

Servers are declared as JSON files in `Public/Configs/MCPServers/`. Example files for all three transports ship under
`MCPServers/_examples/`.

-----

## How It Works

When an `MCPToolCall` node runs, WilmerAI:

1. Loads the server config named by the node's `server` field from `Public/Configs/MCPServers/<name>.json`.
2. Opens a fresh transport connection (subprocess for `stdio`; HTTP for `sse` / `streamable_http`).
3. Initializes an MCP `ClientSession` and calls the named tool with the configured arguments.
4. Closes the connection.
5. Returns the tool's result as a string.

Connections are not pooled. Each invocation is independent.

-----

## Configuration

### Server registry

Servers live in `Public/Configs/MCPServers/` (a peer of `ApiTypes/`, `Endpoints/`, `Presets/`, etc.). The base name of
each JSON file (without `.json`) is the value to put in a node's `server` field.

#### stdio (subprocess)

```json
{
  "transport": "stdio",
  "command": "/absolute/path/to/mcp-server-filesystem",
  "args": ["/path/to/allowed/directory"],
  "env": {},
  "cwd": null
}
```

This runs a server you have already installed locally, so nothing is downloaded when the node runs. If you would
rather use the zero-install quickstart, `"command": "npx"` with `"args": ["-y", "@modelcontextprotocol/server-filesystem", "..."]`
has `npx` download and run the server on demand; be aware that form fetches the package on first use.

* `command` *(required)*: The binary to execute.
* `args` *(optional, default `[]`)*: Command-line arguments to the binary.
* `env` *(optional)*: Environment variables for the subprocess. When omitted, the subprocess inherits a minimal
  default environment provided by the MCP SDK (not Wilmer's full environment).
* `cwd` *(optional)*: Working directory for the subprocess.

#### sse

```json
{
  "transport": "sse",
  "url": "http://localhost:8888/sse",
  "headers": {"Authorization": "Bearer YOUR_TOKEN_HERE"}
}
```

* `url` *(required)*: The SSE endpoint.
* `headers` *(optional)*: Headers to send with the request (typically authentication).

#### streamable_http

```json
{
  "transport": "streamable_http",
  "url": "http://localhost:8888/mcp",
  "headers": {}
}
```

Fields are the same as `sse`.

### Workflow node

The `MCPToolCall` node configuration is documented in detail under the Workflow Details section. The minimum required
fields are:

```json
{
  "type": "MCPToolCall",
  "server": "filesystem",
  "tool": "read_file",
  "arguments": {"path": "/path/to/allowed/directory/example.txt"}
}
```

See [the MCPToolCall node documentation](../Setup/Workflow_Details/Nodes/MCPToolCall.md) for the full reference,
including timeout, variable substitution rules, and error handling.

-----

## Privacy and Security

* **Check the server and tool as well as the connection.** Wilmer starts a local process for `stdio` or connects
  to the configured URL for `sse` and `streamable_http`. A launcher can download packages, and the server or
  tool can make its own network calls.
* **stdio servers run with the privileges of the Wilmer process.** Treat them with the same care you would treat a
  PythonModule script: only run binaries you trust.
* **Secrets in server configs.** Auth tokens placed in `headers` are stored in plaintext in the server config file.
  Do not commit server configs containing real secrets to source control.

Thanks to [iSevenDays](https://github.com/iSevenDays) for contributing to WilmerAI.
