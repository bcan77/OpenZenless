//! Pure-Rust FlatBuffer localization TextMap parser for Zenless Zone Zero.

#[inline]
fn read_le_u16(slice: &[u8], off: usize) -> u16 {
    u16::from_le_bytes(slice[off..off + 2].try_into().unwrap())
}

#[inline]
fn read_le_u32(slice: &[u8], off: usize) -> u32 {
    u32::from_le_bytes(slice[off..off + 4].try_into().unwrap())
}

#[inline]
fn read_le_i32(slice: &[u8], off: usize) -> i32 {
    i32::from_le_bytes(slice[off..off + 4].try_into().unwrap())
}

fn find_flatbuffer_start(buf: &[u8]) -> Option<usize> {
    if buf.len() < 24 {
        return None;
    }

    // Check AnimeStudio Raw TextAsset header: <u32 name_len><name_bytes><pad4><u32 data_len><payload>
    let nlen = read_le_u32(buf, 0) as usize;
    if (1..=128).contains(&nlen) && 8 + nlen < buf.len() {
        let pos = (4 + nlen + 3) & !3;
        if pos + 8 <= buf.len() {
            let dlen = read_le_u32(buf, pos) as usize;
            if (16..=buf.len() - (pos + 4)).contains(&dlen) {
                let candidate = pos + 4;
                if candidate + 4 <= buf.len()
                    && &buf[candidate..candidate + 4] == b"\x0c\x00\x00\x00"
                {
                    return Some(candidate);
                }
            }
        }
    }

    const SIG: &[u8] = b"\x0c\x00\x00\x00\x00\x00\x06\x00\x08\x00\x04\x00\x06\x00";
    if let Some(pos) = buf.windows(SIG.len()).position(|w| w == SIG) {
        return Some(pos);
    }
    if buf.starts_with(b"\x0c\x00\x00\x00") {
        return Some(0);
    }
    None
}

fn read_fb_string(mv: &[u8], pos: usize) -> String {
    if pos + 4 > mv.len() {
        return String::new();
    }
    let rel = read_le_u32(mv, pos) as usize;
    let Some(s_off) = pos.checked_add(rel) else {
        return String::new();
    };
    if s_off + 4 > mv.len() {
        return String::new();
    }
    let slen = read_le_u32(mv, s_off) as usize;
    if slen > 1_000_000 || s_off + 4 + slen > mv.len() {
        return String::new();
    }
    String::from_utf8_lossy(&mv[s_off + 4..s_off + 4 + slen]).into_owned()
}

/// Decode a ZZZ FlatBuffer localization TextAsset (`[(key, text)]`). Pass `limit == 0` for all entries.
pub fn parse_zzz_flatbuffer_textmap(buf: &[u8], limit: usize) -> Vec<(String, String)> {
    let Some(start) = find_flatbuffer_start(buf) else {
        return Vec::new();
    };
    let mv = &buf[start..];
    if mv.len() < 16 {
        return Vec::new();
    }

    let root = read_le_u32(mv, 0) as usize;
    if root + 4 > mv.len() {
        return Vec::new();
    }
    let vt_rel = i64::from(read_le_i32(mv, root));
    let vt_off_i = root as i64 - vt_rel;
    if vt_off_i < 0 {
        return Vec::new();
    }
    let vt_off = vt_off_i as usize;
    if vt_off + 6 > mv.len() {
        return Vec::new();
    }
    let vt_sz = read_le_u16(mv, vt_off) as usize;
    if vt_sz < 6 {
        return Vec::new();
    }
    let f0 = read_le_u16(mv, vt_off + 4) as usize;
    if root + f0 + 4 > mv.len() {
        return Vec::new();
    }
    let vec_rel = read_le_u32(mv, root + f0) as usize;
    let Some(vec_pos) = (root + f0).checked_add(vec_rel) else {
        return Vec::new();
    };
    if vec_pos + 4 > mv.len() {
        return Vec::new();
    }
    let vec_len = read_le_u32(mv, vec_pos) as usize;
    if vec_len > 2_000_000
        || vec_len
            .checked_mul(4)
            .and_then(|b| vec_pos.checked_add(4 + b))
            .is_none_or(|e| e > mv.len())
    {
        return Vec::new();
    }

    let n = if limit > 0 {
        vec_len.min(limit)
    } else {
        vec_len
    };
    let mut out = Vec::with_capacity(n);

    for i in 0..n {
        let epos = vec_pos + 4 + i * 4;
        let t_rel = read_le_u32(mv, epos) as usize;
        let Some(tpos) = epos.checked_add(t_rel) else {
            continue;
        };
        if tpos + 4 > mv.len() {
            continue;
        }
        let evt_rel = i64::from(read_le_i32(mv, tpos));
        let evt_i = tpos as i64 - evt_rel;
        if evt_i < 0 {
            continue;
        }
        let evt = evt_i as usize;
        if evt + 8 > mv.len() {
            continue;
        }
        let ev_sz = read_le_u16(mv, evt) as usize;
        if ev_sz < 8 {
            continue;
        }
        let fo0 = read_le_u16(mv, evt + 4) as usize;
        let fo1 = read_le_u16(mv, evt + 6) as usize;
        if fo0 != 0 && fo1 != 0 && tpos + fo0 + 4 <= mv.len() && tpos + fo1 + 4 <= mv.len() {
            out.push((
                read_fb_string(mv, tpos + fo0),
                read_fb_string(mv, tpos + fo1),
            ));
        }
    }

    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn build_synthetic_textmap(pairs: &[(&str, &str)]) -> Vec<u8> {
        // Root at 0x0c -> vtable at 0x04 -> root[0]=8 -> vtable=[6, 8, 4] -> field0=4
        // vector at 0x18
        let mut buf = Vec::new();
        buf.extend_from_slice(&0x0Cu32.to_le_bytes()); // 0x00 root offset
        buf.extend_from_slice(&6u16.to_le_bytes()); // 0x04 vt_sz
        buf.extend_from_slice(&8u16.to_le_bytes()); // 0x06 tbl_sz
        buf.extend_from_slice(&4u16.to_le_bytes()); // 0x08 field0 off
        buf.extend_from_slice(&0u16.to_le_bytes()); // 0x0A pad
        buf.extend_from_slice(&8i32.to_le_bytes()); // 0x0C root -> vtable back-offset = 8
        buf.extend_from_slice(&8u32.to_le_bytes()); // 0x10 vec offset rel to 0x10 -> 0x18
        buf.extend_from_slice(&0u32.to_le_bytes()); // 0x14 pad

        // 0x18: vector length + placeholder offsets
        let vec_pos = buf.len();
        buf.extend_from_slice(&(pairs.len() as u32).to_le_bytes());
        let slots_start = buf.len();
        buf.resize(slots_start + pairs.len() * 4, 0);

        for (i, (k, v)) in pairs.iter().enumerate() {
            // Entry vtable (8 bytes: sz=8, tbl=12, fo0=4, fo1=8)
            let evt = buf.len();
            buf.extend_from_slice(&8u16.to_le_bytes());
            buf.extend_from_slice(&12u16.to_le_bytes());
            buf.extend_from_slice(&4u16.to_le_bytes());
            buf.extend_from_slice(&8u16.to_le_bytes());

            let tpos = buf.len();
            let epos = slots_start + i * 4;
            let rel_t = (tpos - epos) as u32;
            buf[epos..epos + 4].copy_from_slice(&rel_t.to_le_bytes());

            buf.extend_from_slice(&((tpos - evt) as i32).to_le_bytes()); // back-offset to evt
            let f0_pos = buf.len();
            buf.extend_from_slice(&0u32.to_le_bytes()); // string k offset
            let f1_pos = buf.len();
            buf.extend_from_slice(&0u32.to_le_bytes()); // string v offset

            let k_off = buf.len();
            buf[f0_pos..f0_pos + 4].copy_from_slice(&((k_off - f0_pos) as u32).to_le_bytes());
            buf.extend_from_slice(&(k.len() as u32).to_le_bytes());
            buf.extend_from_slice(k.as_bytes());
            buf.push(0);
            while buf.len() % 4 != 0 {
                buf.push(0);
            }

            let v_off = buf.len();
            buf[f1_pos..f1_pos + 4].copy_from_slice(&((v_off - f1_pos) as u32).to_le_bytes());
            buf.extend_from_slice(&(v.len() as u32).to_le_bytes());
            buf.extend_from_slice(v.as_bytes());
            buf.push(0);
            while buf.len() % 4 != 0 {
                buf.push(0);
            }
        }
        let _ = vec_pos;
        buf
    }

    #[test]
    fn parses_raw_and_prefixed_textmaps() {
        let fb =
            build_synthetic_textmap(&[("Avatar_Anby", "Anby Demara"), ("Stage_01", "Random Play")]);
        let parsed = parse_zzz_flatbuffer_textmap(&fb, 0);
        assert_eq!(
            parsed,
            vec![
                ("Avatar_Anby".to_string(), "Anby Demara".to_string()),
                ("Stage_01".to_string(), "Random Play".to_string()),
            ]
        );

        // Wrap with AnimeStudio Raw TextAsset header
        let mut wrapped = Vec::new();
        wrapped.extend_from_slice(&7u32.to_le_bytes());
        wrapped.extend_from_slice(b"TextMap");
        wrapped.push(0); // pad to 12
        wrapped.extend_from_slice(&(fb.len() as u32).to_le_bytes());
        wrapped.extend_from_slice(&fb);

        let limited = parse_zzz_flatbuffer_textmap(&wrapped, 1);
        assert_eq!(limited.len(), 1);
        assert_eq!(limited[0].0, "Avatar_Anby");
    }
}
