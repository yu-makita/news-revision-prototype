-- Reuse the existing age column. Legacy column order and IDs remain unchanged.
BEGIN;
ALTER TABLE app.participants
    ADD COLUMN display_name text NOT NULL DEFAULT '',
    ADD COLUMN affiliation text NOT NULL DEFAULT '',
    ADD COLUMN position text NOT NULL DEFAULT '';
ALTER TABLE app.participants
    ADD CONSTRAINT participant_display_name_length CHECK(char_length(display_name)<=80),
    ADD CONSTRAINT participant_affiliation_length CHECK(char_length(affiliation)<=160),
    ADD CONSTRAINT participant_position_length CHECK(char_length(position)<=80);
COMMIT;
