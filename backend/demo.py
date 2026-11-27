"""Deterministic sample repositories for the disconnected workspace."""
from datetime import datetime, timedelta, timezone

REPOS = [
    {"name": "orbit-labs/web-platform", "description": "The frontend platform for the Orbit workspace.", "private": False},
    {"name": "orbit-labs/design-system", "description": "Shared components, styles, and design tokens for Orbit.", "private": False},
]
AUTHORS = ["sarahchen", "alexmorgan", "maya-patel", "jordanlee", "danielkim", "oliviaross"]
WEB = [
    ("Add keyboard shortcuts to the command menu", "feature", "open"),
    ("Fix layout shift on the settings page", "bug", "merged"),
    ("Update onboarding flow for new workspaces", "feature", "open"),
    ("Document the authentication setup", "docs", "open"),
    ("Remove deprecated navigation components", "cleanup", "closed"),
    ("Improve loading states in the activity feed", "enhancement", "merged"),
    ("Align the mobile navigation with the sidebar", "bug", "open"),
    ("Add timezone preferences to profiles", "feature", "open"),
    ("Cache the workspace activity summary", "enhancement", "merged"),
    ("Refresh screenshots in the setup guide", "docs", "merged"),
    ("Show a fallback for deleted members", "bug", "open"),
    ("Simplify notification grouping", "cleanup", "closed"),
    ("Update the workspace switcher", "feature", "merged"),
    ("Improve focus management in dialogs", "enhancement", "open"),
    ("Fix date formatting in exports", "bug", "merged"),
    ("Share search state between views", "feature", "closed"),
    ("Add examples for the event API", "docs", "merged"),
    ("Remove unused theme variables", "cleanup", "open"),
]
DESIGN = [
    ("Add size variants to the button component", "feature", "open"),
    ("Correct contrast in the warning palette", "bug", "merged"),
    ("Document typography tokens", "docs", "open"),
    ("Refine spacing in compact tables", "enhancement", "closed"),
    ("Remove legacy border tokens", "cleanup", "merged"),
]
START = datetime.now(timezone.utc)


def pulls(repo):
    items = WEB if repo == REPOS[0]["name"] else DESIGN
    return [
        {"number": 248 - i, "title": title, "label": label, "state": state,
         "author": AUTHORS[i % len(AUTHORS)], "url": None, "avatar": None,
         "updated": (START - timedelta(hours=[2, 4, 6, 9, 14, 22][i % 6] + 24 * (i // 6))).isoformat()}
        for i, (title, label, state) in enumerate(items)
    ]
