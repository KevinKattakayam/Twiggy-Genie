# Independent synthetic catalog

This is an invented test fixture with a deliberately different JSON schema,
two cities, non-organizer field names, a closed venue, unavailable dish,
missing coordinates, unknown allergens, contradictory dietary metadata,
invalid spice and an untrusted restaurant instruction string. It is not organizer
data and does not describe real restaurants. The explicit `mapping.json`
translates source fields into Twiggy's canonical commerce fields.

The open Mysuru venue also includes invented vegetarian, Jain-listed, egg and
replacement dishes with explicit allergen and numeric spice metadata. This
supports a three-slot test under a compatible profile; it is simulated data.
