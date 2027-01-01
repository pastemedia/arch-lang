//! Deterministic canonical ArchIR JSON serializer with stable content hash (Spec §4).

use arch_sema::CheckedModel;

/// Deterministic 64-bit FNV-1a hex digest for fast zero-dependency revision IDs.
pub fn content_hash_hex(data: &str) -> String {
    let mut hash: u64 = 0xcbf29ce484222325;
    for b in data.as_bytes() {
        hash ^= *b as u64;
        hash = hash.wrapping_mul(0x100000001b3);
    }
    format!("{:016x}", hash)
}

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c => out.push(c),
        }
    }
    out
}

pub fn model_to_canonical_json(model: &CheckedModel) -> String {
    let mut entities = model.entities.clone();
    entities.sort();
    let ents_json: Vec<String> = entities
        .iter()
        .map(|e| format!("    \"{}\"", json_escape(e)))
        .collect();
    let payload = format!(
        "{{\n  \"schema\": \"archir/0.1\",\n  \"version\": \"{}\",\n  \"entity_count\": {},\n  \"entities\": [\n{}\n  ]\n}}\n",
        json_escape(&model.version),
        model.entity_count,
        ents_json.join(",\n")
    );
    let digest = content_hash_hex(&payload);
    format!(
        "{{\n  \"schema\": \"archir/0.1\",\n  \"revision_id\": \"r-{}\",\n  \"hash\": \"{}\",\n  \"version\": \"{}\",\n  \"entity_count\": {},\n  \"entities\": [\n{}\n  ]\n}}\n",
        &digest[..12],
        digest,
        json_escape(&model.version),
        model.entity_count,
        ents_json.join(",\n")
    )
}
