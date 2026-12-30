"""Words people use when prompting AI agents. Given to the recognizer as context, together with the user's dictionary."""

PROMPT_TERMS = [
    "MegaCook", "Mega Swarm", "Swarm it", "Zerg it", "ultrathink", "YOLO", "vibe coding", "one-shot",
    "Claude", "Claude Code", "Codex", "ChatGPT", "Gemini", "Cursor", "Wispr Flow", "Opus", "Sonnet", "Anthropic", "OpenAI",
    "prompt", "system prompt", "agent", "subagent", "MCP", "skill", "context window", "token", "workflow",
    "GitHub", "git", "commit", "push", "pull request", "merge", "branch", "main", "rebase", "issue", "release", "README",
    "frontend", "backend", "fullstack", "API", "endpoint", "webhook", "JSON", "SQL", "Docker", "Docker Compose", "Kubernetes",
    "React", "Next.js", "TypeScript", "JavaScript", "Python", "Node.js", "Tailwind", "HTML", "CSS", "Figma",
    "Vercel", "Supabase", "Firebase", "Postgres", "Redis", "Stripe", "Notion", "Slack", "Telegram",
    "deploy", "production", "staging", "bug", "fix", "feature", "refactoring", "debug", "log", "test", "CI", "MVP",
    "landing page", "UI", "UX", "dashboard", "DMG", "MacBook",
]

# How the recognizer still writes some of them. None of these are words anyone would mean literally.
KNOWN_FIXES = {
    **dict.fromkeys(["Zergid", "Zerg id", "Zergit", "Zerkal", "Zirkal", "зерг ит", "зергит", "зёрг ит"], "Zerg it"),
    **dict.fromkeys(["Swarmit", "Swarm id", "сворм ит", "сварм ит", "свормит"], "Swarm it"),
    **dict.fromkeys(["Mega Cook", "Megacook", "мегакук", "мега кук"], "MegaCook"),
    **dict.fromkeys(["мега сворм", "мега сварм", "мегасворм", "Megaswarm"], "Mega Swarm"),
    **dict.fromkeys(["Claude код", "Claud код", "клод код", "клауд код", "Cloud Code"], "Claude Code"),
    **dict.fromkeys(["Whisper Flow", "Whisperflow", "Wisper Flow", "виспр флоу", "виспер флоу"], "Wispr Flow"),
}
