# Database: entity-relationship diagram

Generated from `backend/app/models/tables.py` by `backend/tools/make_erd.py`. Do not edit by hand: change the models, write a migration, and run the tool again. A test fails if this file is out of date.

10 tables. The migrations that build them are in `backend/alembic/versions/`.

```mermaid
erDiagram
    organisations |o--o{ users : organisation_id
    organisations ||--o{ patients : organisation_id
    users |o--o| patients : user_id
    users ||--o{ refresh_tokens : user_id
    patients ||--o{ consents : patient_id
    users ||--o{ consents : recorded_by
    users ||--o{ link_codes : created_by
    patients ||--o{ link_codes : patient_id
    organisations ||--o{ scans : organisation_id
    patients ||--o{ scans : patient_id
    users ||--o{ scans : uploaded_by
    scans ||--o{ analyses : scan_id
    analyses ||--o{ reports : analysis_id
    organisations ||--o{ reports : organisation_id
    patients ||--o{ reports : patient_id
    scans ||--o| reports : scan_id
    users |o--o{ reports : signed_by
    audit_logs {
        string id PK "required"
        datetime occurred_at "required"
        string organisation_id
        string actor_id
        string actor_name
        string actor_role
        string action "required"
        string resource_type "required"
        string resource_id
        string patient_id
        json details "required"
    }
    organisations {
        string id PK "required"
        string name "required"
        string type "required"
        datetime created_at "required"
    }
    users {
        string id PK "required"
        string email UK "required"
        string password_hash "required"
        string full_name "required"
        string phone
        string role "required"
        boolean must_change_password "required"
        string organisation_id FK
        datetime created_at "required"
    }
    patients {
        string id PK "required"
        string organisation_id FK "required"
        string user_id FK,UK
        string full_name "required"
        date date_of_birth "required"
        string sex "required"
        string phone
        string email
        string medical_record_number
        json risk_factors "required"
        datetime created_at "required"
        datetime updated_at "required"
    }
    refresh_tokens {
        string id PK "required"
        string user_id FK "required"
        string token_hash UK "required"
        datetime expires_at "required"
        datetime revoked_at
        datetime created_at "required"
    }
    consents {
        string id PK "required"
        string patient_id FK "required"
        string type "required"
        boolean granted "required"
        string method "required"
        text note
        string recorded_by FK "required"
        datetime recorded_at "required"
    }
    link_codes {
        string id PK "required"
        string patient_id FK "required"
        string code_hash UK "required"
        string created_by FK "required"
        datetime expires_at "required"
        datetime used_at
    }
    scans {
        string id PK "required"
        string patient_id FK "required"
        string organisation_id FK "required"
        string eye "required"
        datetime captured_at "required"
        string uploaded_by FK "required"
        datetime uploaded_at "required"
        string storage_key "required"
        string sha256 "required"
        int width "required"
        int height "required"
    }
    analyses {
        string id PK "required"
        string scan_id FK "required"
        string status "required"
        string outcome
        string model_name
        string model_version
        json quality
        string prediction
        float probability
        float threshold
        string heatmap_key
        string abstain_reason
        string error_code
        string error_message
        json details
        int attempts "required"
        string requested_by
        datetime queued_at "required"
        datetime started_at
        datetime completed_at
    }
    reports {
        string id PK "required"
        string scan_id FK,UK "required"
        string patient_id FK "required"
        string organisation_id FK "required"
        string analysis_id FK "required"
        string status "required"
        int version "required"
        text draft_text "required"
        string clinician_assessment
        string recommendation
        text clinician_notes
        text decision_comment
        string signed_by FK
        string signed_by_name
        datetime signed_at
        datetime created_at "required"
        datetime updated_at "required"
    }
```

## What each table is for

| Table | Purpose | Columns |
|---|---|---|
| `analyses` | One run of the model on a scan. This table is also the work queue (`status`). | 20 |
| `audit_logs` | Who did what to which record, and when. Rows are only ever added. | 11 |
| `consents` | Each time consent was given or withdrawn. Rows are added, never changed; the newest one counts. | 8 |
| `link_codes` | One-time codes a clinic gives a patient to connect their account to their record. Only a hash is stored. | 6 |
| `organisations` | A clinic or hospital. Every clinical record belongs to exactly one. | 4 |
| `patients` | The clinic's record of a person. `user_id` links it to that person's own account, once they redeem a link code. | 12 |
| `refresh_tokens` | Signed-in sessions. Only a hash of the token is stored. | 6 |
| `reports` | One report per scan: the draft, the doctor's assessment and the sign-off. | 17 |
| `scans` | An uploaded fundus photograph: where the file is, its checksum and size. | 11 |
| `users` | An account: admin, doctor or patient. Staff belong to an organisation. | 9 |

## Notes

- Photographs and heat maps are files in the object store, not rows. The tables hold only the file's key (`scans.storage_key`, `analyses.heatmap_key`).
- Identifiers are UUIDs stored as 36-character text, so the same schema runs on SQLite (development, tests) and PostgreSQL.
- Every date-time is stored in UTC.
- `audit_logs` has no foreign keys on purpose: a log row must survive whatever it refers to.
