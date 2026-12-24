# Security

## Reporting a problem

Please report security problems privately, not in a public issue: open the repository's **Security** tab and choose **Report a vulnerability**.

Say what you did, what happened and which version or commit you used. This is a small project maintained in spare time, so no response time is promised. Fixes go to `main`.

## Do not post real network data

Scan exports, screenshots and logs can list network names and access point addresses, and those can reveal where you were. Before you attach anything to an issue or pull request:

- replace network names and BSSIDs with placeholders
- cover them in screenshots
- leave out floor plans and site names

Exported `.csv` files are ignored by git, so they are not committed by accident. That does not protect screenshots or text you paste.

## What the app does

It reads and scans with the Windows Wi-Fi interface. It does not connect, disconnect or change network profiles. The exe built by CI is not signed.
