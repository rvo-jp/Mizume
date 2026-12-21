mod policy;

fn weekly() -> Vec<u32> {
    policy::rows(::core::option::Option::Some(2))
}

fn export() -> Vec<u32> {
    policy::rows(::core::option::Option::None)
}

fn main() {
    assert_eq!(weekly(), vec![1, 2]);
    assert_eq!(export(), vec![1, 2, 3, 4]);
}
