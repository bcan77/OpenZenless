//! Statically linked HoYo-patched ACL v2 decompression bridge (`ZZZACLClip`).

use std::ffi::CStr;
use std::os::raw::c_char;

#[repr(C)]
#[derive(Default)]
struct OzAclClipOut {
    times: *mut f32,
    times_count: i32,
    values: *mut f32,
    values_count: i32,
    num_transform_tracks: u32,
    num_scalar_tracks: u32,
}

extern "C" {
    fn oz_acl_decompress_zzz(
        transform_data: *const u8,
        transform_size: i32,
        scalar_data: *const u8,
        scalar_size: i32,
        db_data: *const u8,
        db_size: i32,
        bulk_data: *const u8,
        bulk_size: i32,
        out: *mut OzAclClipOut,
        err_buf: *mut c_char,
        err_buf_len: i32,
    ) -> i32;

    fn oz_acl_free_clip(out: *mut OzAclClipOut);
}

/// Decompressed ACL clip samples ordered frame-major (`times.len()` frames):
/// each frame holds `10 * num_transform_tracks + num_scalar_tracks` floats (`QVVF` + `float1`).
#[derive(Debug, Clone, Default)]
pub struct DecodedAclClip {
    pub times: Vec<f32>,
    pub values: Vec<f32>,
    pub num_transform_tracks: u32,
    pub num_scalar_tracks: u32,
}

struct ClipOutGuard(OzAclClipOut);

impl Drop for ClipOutGuard {
    fn drop(&mut self) {
        // SAFETY: `self.0` was zeroed or initialized by `oz_acl_decompress_zzz`.
        unsafe {
            oz_acl_free_clip(&mut self.0);
        }
    }
}

/// Decompress split ZZZ ACL transform (`qvvf`) and HoYo scalar (`float1f`) blobs.
pub fn decompress_zzz_acl(
    transform_data: &[u8],
    scalar_data: &[u8],
    database_data: &[u8],
    bulk_data: &[u8],
) -> Result<DecodedAclClip, String> {
    let t_len = i32::try_from(transform_data.len())
        .map_err(|_| "ACL transform buffer exceeds i32 length".to_string())?;
    let s_len = i32::try_from(scalar_data.len())
        .map_err(|_| "ACL scalar buffer exceeds i32 length".to_string())?;
    let d_len = i32::try_from(database_data.len())
        .map_err(|_| "ACL database buffer exceeds i32 length".to_string())?;
    let b_len = i32::try_from(bulk_data.len())
        .map_err(|_| "ACL bulk buffer exceeds i32 length".to_string())?;

    let mut guard = ClipOutGuard(OzAclClipOut::default());
    let mut err_buf = [0u8; 512];

    let rc = unsafe {
        oz_acl_decompress_zzz(
            if t_len > 0 {
                transform_data.as_ptr()
            } else {
                std::ptr::null()
            },
            t_len,
            if s_len > 0 {
                scalar_data.as_ptr()
            } else {
                std::ptr::null()
            },
            s_len,
            if d_len > 0 {
                database_data.as_ptr()
            } else {
                std::ptr::null()
            },
            d_len,
            if b_len > 0 {
                bulk_data.as_ptr()
            } else {
                std::ptr::null()
            },
            b_len,
            &mut guard.0,
            err_buf.as_mut_ptr().cast::<c_char>(),
            err_buf.len() as i32,
        )
    };

    if rc != 0 {
        let nul_pos = err_buf
            .iter()
            .position(|&b| b == 0)
            .unwrap_or(err_buf.len() - 1);
        let msg = CStr::from_bytes_with_nul(&err_buf[..=nul_pos])
            .ok()
            .and_then(|c| c.to_str().ok())
            .unwrap_or("ACL decompression failed");
        return Err(msg.to_string());
    }

    let t_cnt = usize::try_from(guard.0.times_count.max(0)).unwrap_or(0);
    let v_cnt = usize::try_from(guard.0.values_count.max(0)).unwrap_or(0);
    let times = if t_cnt > 0 && !guard.0.times.is_null() {
        unsafe { std::slice::from_raw_parts(guard.0.times, t_cnt) }.to_vec()
    } else {
        Vec::new()
    };
    let values = if v_cnt > 0 && !guard.0.values.is_null() {
        unsafe { std::slice::from_raw_parts(guard.0.values, v_cnt) }.to_vec()
    } else {
        Vec::new()
    };

    Ok(DecodedAclClip {
        times,
        values,
        num_transform_tracks: guard.0.num_transform_tracks,
        num_scalar_tracks: guard.0.num_scalar_tracks,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_and_truncated_inputs_return_safe_results() {
        let empty = decompress_zzz_acl(&[], &[], &[], &[]).unwrap();
        assert!(empty.times.is_empty());
        assert!(empty.values.is_empty());

        let trunc = decompress_zzz_acl(&[1, 2, 3, 4], &[], &[], &[]);
        assert!(trunc.is_err());

        let bad_magic = decompress_zzz_acl(&[0xAB; 64], &[], &[], &[]);
        assert!(bad_magic.is_err());
    }
}
