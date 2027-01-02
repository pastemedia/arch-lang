//! C-ABI & WebAssembly kernel bridge (`cdylib`) for Python `ctypes` FFI and in-browser ArchStudio WASM.
//!
//! Exports deterministic linear-memory entrypoints requiring zero external crates (`wasm-bindgen` free),
//! compiling identically to `libarch_wasm.so`/`.dll`/`.dylib` and `wasm32-unknown-unknown` `.wasm`.

use std::cell::RefCell;
use std::slice;

use arch_analysis::{apply_compact_patch_json, check_source_json, clash_report_to_json, detect_clashes};
use arch_ir::model_to_canonical_json;
use arch_sema::analyze;
use arch_syntax::{format_document, parse_source};
use arch_types::Severity;

thread_local! {
    static RESULT_BUF: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
}

fn store_result(s: String) -> usize {
    let bytes = s.into_bytes();
    let len = bytes.len();
    RESULT_BUF.with(|cell| {
        *cell.borrow_mut() = bytes;
    });
    len
}

unsafe fn read_utf8<'a>(ptr: *const u8, len: usize) -> &'a str {
    if ptr.is_null() || len == 0 {
        return "";
    }
    let bytes = unsafe { slice::from_raw_parts(ptr, len) };
    std::str::from_utf8(bytes).unwrap_or("")
}

#[no_mangle]
pub extern "C" fn arch_alloc(len: usize) -> *mut u8 {
    if len == 0 {
        return std::ptr::NonNull::<u8>::dangling().as_ptr();
    }
    let mut buf = Vec::<u8>::with_capacity(len);
    let ptr = buf.as_mut_ptr();
    std::mem::forget(buf);
    ptr
}

#[no_mangle]
pub extern "C" fn arch_free(ptr: *mut u8, len: usize) {
    if ptr.is_null() || len == 0 {
        return;
    }
    unsafe {
        let _ = Vec::from_raw_parts(ptr, 0, len);
    }
}

#[no_mangle]
pub extern "C" fn arch_result_ptr() -> *const u8 {
    RESULT_BUF.with(|cell| cell.borrow().as_ptr())
}

#[no_mangle]
pub extern "C" fn arch_result_len() -> usize {
    RESULT_BUF.with(|cell| cell.borrow().len())
}

#[no_mangle]
pub extern "C" fn arch_check_json(src_ptr: *const u8, src_len: usize) -> usize {
    let src = unsafe { read_utf8(src_ptr, src_len) };
    store_result(check_source_json(src))
}

#[no_mangle]
pub extern "C" fn arch_clash_json(src_ptr: *const u8, src_len: usize) -> usize {
    let src = unsafe { read_utf8(src_ptr, src_len) };
    let mut diags = Vec::new();
    let doc = parse_source(src, "model.arch", &mut diags);
    let model = analyze(&doc, &mut diags);
    if diags.iter().any(|d| d.severity == Severity::Error) {
        return store_result("{\"schema\": \"archclash/0.2\", \"ok\": false, \"error\": \"Source contains compile errors\", \"summary\": {\"errors\": 0, \"warnings\": 0, \"info\": 0, \"total\": 0}, \"findings\": []}\n".to_string());
    }
    let rep = detect_clashes(&model);
    store_result(clash_report_to_json(&rep))
}

#[no_mangle]
pub extern "C" fn arch_ir_json(src_ptr: *const u8, src_len: usize) -> usize {
    let src = unsafe { read_utf8(src_ptr, src_len) };
    let mut diags = Vec::new();
    let doc = parse_source(src, "model.arch", &mut diags);
    let model = analyze(&doc, &mut diags);
    store_result(model_to_canonical_json(&model))
}

#[no_mangle]
pub extern "C" fn arch_format_source(src_ptr: *const u8, src_len: usize) -> usize {
    let src = unsafe { read_utf8(src_ptr, src_len) };
    let mut diags = Vec::new();
    let doc = parse_source(src, "model.arch", &mut diags);
    if diags.iter().any(|d| d.severity == Severity::Error) {
        return store_result(String::new());
    }
    store_result(format_document(&doc))
}

#[no_mangle]
pub extern "C" fn arch_apply_patch_json(
    src_ptr: *const u8,
    src_len: usize,
    patch_ptr: *const u8,
    patch_len: usize,
    rev_ptr: *const u8,
    rev_len: usize,
) -> usize {
    let src = unsafe { read_utf8(src_ptr, src_len) };
    let patch = unsafe { read_utf8(patch_ptr, patch_len) };
    let rev_s = unsafe { read_utf8(rev_ptr, rev_len) };
    let host_rev = if rev_s.trim().is_empty() { None } else { Some(rev_s.trim()) };
    store_result(apply_compact_patch_json(src, patch, host_rev))
}
