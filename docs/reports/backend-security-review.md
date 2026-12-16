# Security review, 27 November 2026

An independent reviewer read the backend without being told what the author thought of it, and was asked for real, exploitable problems only. The reviewer confirmed each finding by running code against a throwaway copy of the application.

**Headline.** The reviewer found no way for a patient, a staff member of another organisation, or an unauthenticated caller to read data they should not. Ten other problems were found. All ten are fixed, each has at least one test that fails without the fix, and the fixes are in contract version 0.1.3.

## The ten findings

| # | Problem | Severity | What was done |
|---|---|---|---|
| 1 | A doctor could sign a report built from an analysis they had not seen. If the model was run again while a report was open, an edit or an approval prepared for the old draft was applied to the new one. In a narrow timing window a report could even be frozen as signed with no assessment at all. | medium | Every edit and decision must now name the `version` of the report it was made against. Each write is one database statement that succeeds only for that version, only while the report is unsigned, and (for approval) only when the assessment and recommendation are present and no analysis is running. A stale write answers `409 report_changed`. |
| 2 | Withdrawing consent stopped new uploads but not new analyses of photographs already stored, and a job already waiting in the queue still ran. | medium | Running an analysis again needs consent in force. The worker checks consent again just before the model runs; a withdrawn job ends as failed with `consent_withdrawn` and the model is not called. |
| 3 | Anyone, signed in or not, could make the server receive and store an upload of any size: the 15 MB check ran only after the whole body had been stored. | low to medium | A size guard now sits in front of the application. A request that declares too large a body is refused before it is read; a body with no declared size is counted as it arrives and cut off. Measured over a real connection: 20 MB and 60 MB get `413`, 300 MB has its connection closed in under half a second, and nothing is written to storage. |
| 4 | Five wrong passwords for a known email locked the real owner out, from anywhere, for 15 minutes. And thirty guesses sent at the same instant all got through, because failures were counted after the slow password check. | low | Attempts are counted when they start, under a lock, so parallel guesses cannot outrun the count. The limit of five is per email and caller address, so a guesser elsewhere does not lock the owner out; a second limit of twenty per email caps a guesser who changes address. |
| 5 | An admin could not sign reports, but could create a doctor account with a password of their choosing and sign as that doctor. And the "temporary" password an admin set for a real doctor could never be changed. | low to medium | An account created by an admin can do nothing until its owner replaces the temporary password with `POST /me/password`; after that the admin's password no longer works. Changing a password signs out the account's other sessions. See "what remains" for the part this does not solve. |
| 6 | Guessing a patient link code was limited to five tries per account, but accounts were free to create. | low | Link-code attempts are also limited per caller address (twenty), and registrations per address are capped (ten per fifteen minutes). |
| 7 | Two refresh requests with the same token, arriving together, both succeeded. | low | A refresh token is spent with one statement that succeeds only while it is unused. Of eight simultaneous requests, exactly one succeeds. |
| 8 | A file link whose signature contained a non-ASCII character caused a server error (500) instead of "not found". | low | The signature's shape is checked before it is compared. |
| 9 | The doctor's name shown on a signed report was read from the account at viewing time, so renaming the account afterwards changed the name on the signed report. | low | The signer's name is stored with the report at the moment of signing. |
| 10 | A 191 KB PNG file declaring 60 megapixels was accepted and decoded, using about 240 MB of memory. | low | The pixel limit is 30 megapixels, and at most two images are decoded at a time. |

## Checked and found sound

The reviewer also reported the areas that were examined and held: role checks on every route; the organisation wall on every read, write and list; the patient's view (signed reports only, with no model output); token handling (`alg: none`, wrong key, wrong type, missing expiry, a file signature used as a token all refused); file links (signature moved to another file, path traversal, encoded traversal all refused); upload content checks; the job queue (no double run); SQL injection and the search field; and error messages (no internals leak).

## What remains

These are known and are not fixed. They are listed so that nobody is surprised by them.

- **An admin can still create a new doctor identity and use it.** The temporary-password rule protects real doctors' accounts from their admin, but an admin who invents "Dr. X", sets its password and then changes it themselves holds a working doctor account. The audit log records that the admin created the account and that the account signed. Preventing it, rather than recording it, needs doctor accounts to be verified by someone other than the clinic's own admin.
- **A guesser can still block sign-in for one email**, by sending twenty wrong passwords every fifteen minutes from changing addresses. Existing sessions of that user keep working.
- **A doctor can rename their own account before signing**, so the name on a report is whatever the account was called at that moment. The audit log keeps the account's ID.
- **The limits live in the memory of one server process.** With several processes each would count separately.
- **Caller addresses are only as good as the deployment.** Behind a reverse proxy the server must be started with forwarded headers enabled, or every caller appears to be the proxy.
- **One clinic can slow the others**: all organisations share one job queue.
- **There is no way to deactivate an account**, and failed link-code guesses are not written to the audit log.
- **Deployment security is not done**: no TLS, no reverse proxy, no security headers, the try-it page is public, and stored data is not encrypted.

## How the fixes were checked

Seventeen tests in `tests/test_security_review.py`, one or more per finding. For each fix, the fix was undone and the tests run again to confirm that one fails; then it was restored. One of those checks showed that a test did not actually depend on its fix (a decision that named an old version was refused for a different reason), and the test was strengthened until it did.

Finding 3 was also checked against a running server over a real network connection (`scripts/live_limits.py`), because the automated tests talk to the application in memory. That check found a second problem the in-memory tests could not see: the first version of the fix refused oversized uploads correctly but closed the connection so early that the client saw a network error instead of "too large". The server now reads and discards a moderately oversized body before answering.
