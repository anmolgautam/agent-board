# Security

## Report a concern privately

Use the repository's **Security → Report a vulnerability** form on GitHub. This sends the report privately to the maintainers. If the form is missing, wait until private reporting is enabled before sharing details. Keep details out of public issues, discussions and pull requests until the maintainer coordinates disclosure with you.

Include the affected version or commit, platform, expected behavior and a short description of the impact. Use synthetic examples. Remove credentials, browser links, personal paths, board data and message text from any evidence.

## Deployment boundary

Agent Board is for cooperating tools on one person's computer. The CLI communicates through a Unix socket and the browser connects over loopback. Keep the service local and use agents you trust with your operating-system account. Worktrees separate edits within a project. Operating-system permissions determine which files a process can read.

Run browser sign-in commands from your own interactive terminal. Keep the board's data and state directories private, including their backups. See the [owner guide](docs/guide.md#day-to-day) for the default locations and how to isolate a test board.
