fn main() {
    println!(
        "cargo:rustc-env=OPTIMIZER_TAG={}",
        optimizer::observer_tag()
    );
}
