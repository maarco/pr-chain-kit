# Stale PR sweeper

The scheduled stale PR sweep lists and labels open pull requests with no commit or review activity for five or more days. It parses issue links in each PR body for the digest; an issue reference too long for Python's integer conversion is ignored so it cannot stop the sweep.
