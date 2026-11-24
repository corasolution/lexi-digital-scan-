"""TEST-ONLY licence key pair. Public on purpose: it signs test licences and is built only into
TEST sidecars. Release builds must use Lexi Core's own key (scripts/build-engine.sh refuses this one
when LEXI_RELEASE=1)."""
TEST_PRIVATE = "M+dF+3xf38je2r1WJQ6PB36Wl7PfcHv1JFaQXooEtdo="
TEST_PUBLIC = "/vmEfEDZ82EA59K+yrWjXgR/jfgJ4YlsoT9OwEo83k4="
