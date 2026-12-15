fn main() {
    println!("cargo:rerun-if-changed=csrc/oz_acl_bridge.cpp");
    println!("cargo:rerun-if-changed=vendor/acl/decompression/impl/decompression.hoyo.h");

    let mut build = cc::Build::new();
    build
        .cpp(true)
        .std("c++17")
        .file("csrc/oz_acl_bridge.cpp")
        .include("vendor")
        .warnings(false);

    let compiler = build.get_compiler();
    if compiler.is_like_msvc() {
        build.flag("/EHsc");
    } else {
        build.flag("-fexceptions");
    }

    build.compile("oz_acl");
}
