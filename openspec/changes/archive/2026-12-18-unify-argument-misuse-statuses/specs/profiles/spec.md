# Spec Delta

## ADDED Requirements

### Requirement: A malformed profile argument refuses with invalid_profile

The `profile` argument of `describe_profile` and `set_profile` SHALL be a repository-relative name, optionally qualified as `repository:profile` — inline or through the `repository` parameter, exactly one way. An empty, absolute, `..`-carrying, or otherwise malformed name, and a qualification given both ways, SHALL refuse with `invalid_profile` and a reason naming the violation, changing nothing. A well-formed name that resolves to nothing keeps reporting `profile_not_found`.

#### Scenario: An empty name refuses

- **WHEN** `describe_profile` or `set_profile` is called with an empty `profile`
- **THEN** the result carries `invalid_profile` naming the empty name, and nothing is changed

#### Scenario: An absolute or traversing name refuses

- **WHEN** the `profile` argument is an absolute path or carries a `..` component
- **THEN** the result carries `invalid_profile` stating that profile names are repository-relative paths

#### Scenario: A doubled qualification refuses

- **WHEN** the `profile` argument is qualified inline as `repository:profile` while the `repository` parameter is given too
- **THEN** the result carries `invalid_profile` stating to qualify the profile one way or the other

#### Scenario: A malformed inline qualification refuses

- **WHEN** the inline qualification is missing either side, such as `repo:` or `:profile`
- **THEN** the result carries `invalid_profile` naming the malformed qualification