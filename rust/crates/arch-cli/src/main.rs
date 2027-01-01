//! Native ArchLang compiler CLI (`arch-rs`, Spec §10 exit-code contract).

use std::env;
use std::fs;
use std::process::ExitCode;

use arch_ir::model_to_canonical_json;
use arch_sema::analyze;
use arch_syntax::{format_document, parse_source};

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    if args.len() < 3 {
        eprintln!("Usage: arch-rs <check|ir|fmt> <file.arch>");
        return ExitCode::from(2);
    }
    let cmd = args[1].as_str();
    let path = &args[2];
    let src = match fs::read_to_string(path) {
        Ok(s) => s,
        Err(err) => {
            eprintln!("I/O error reading '{}': {}", path, err);
            return ExitCode::from(5);
        }
    };

    let mut diags = Vec::new();
    let doc = parse_source(&src, path, &mut diags);

    if cmd == "fmt" {
        if diags.iter().any(|d| d.severity == arch_types::Severity::Error) {
            for d in &diags {
                eprintln!("{} {}: {}", d.severity.as_str().to_uppercase(), d.code, d.message);
            }
            return ExitCode::from(2);
        }
        print!("{}", format_document(&doc));
        return ExitCode::SUCCESS;
    }

    let model = analyze(&doc, &mut diags);
    for d in &diags {
        eprintln!("{} {}: {}", d.severity.as_str().to_uppercase(), d.code, d.message);
    }
    if diags.iter().any(|d| d.severity == arch_types::Severity::Error) {
        let has_geom = diags.iter().any(|d| d.code.starts_with("E3"));
        return ExitCode::from(if has_geom { 3 } else { 2 });
    }

    match cmd {
        "check" => {
            println!("OK ({} entities, @version {})", model.entity_count, model.version);
            ExitCode::SUCCESS
        }
        "ir" => {
            print!("{}", model_to_canonical_json(&model));
            ExitCode::SUCCESS
        }
        _ => {
            eprintln!("Unknown command '{}'. Expected check, ir, or fmt.", cmd);
            ExitCode::from(2)
        }
    }
}
