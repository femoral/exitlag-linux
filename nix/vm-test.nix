# VM test of nix/module.nix: polkit start/stop by the user, nftables table lifecycle, a game-port
# connection redirected and passed through directly (no ExitLag in the VM, so the shim is
# unreachable). Run from the repo root:
#   nix build --impure -L --expr '(builtins.getFlake "nixpkgs").legacyPackages.x86_64-linux.callPackage ./nix/vm-test.nix { }'
{ testers }:
testers.runNixOSTest {
  name = "exitlag-redirect";
  nodes = {
    server =
      { pkgs, ... }:
      {
        networking.firewall.allowedTCPPorts = [ 21360 ];
        systemd.services.echo = {
          wantedBy = [ "multi-user.target" ];
          serviceConfig.ExecStart = "${pkgs.socat}/bin/socat TCP-LISTEN:21360,fork,reuseaddr SYSTEM:'echo from-server'";
        };
      };
    client =
      { pkgs, ... }:
      {
        imports = [ ./module.nix ];
        users.users.alice.isNormalUser = true;
        services.exitlag-redirect = {
          enable = true;
          user = "alice";
        };
        environment.systemPackages = [
          pkgs.socat
          pkgs.nftables
        ];
      };
  };
  testScript = ''
    start_all()
    server.wait_for_unit("echo.service")
    server.wait_for_open_port(21360)
    client.wait_for_unit("multi-user.target")

    client.fail("nft list table ip exitlag_redirect")
    client.succeed("su alice -c 'systemctl start exitlag-redirect.service'")  # polkit, no password
    client.wait_for_open_port(47801)
    client.succeed("nft list table ip exitlag_redirect | grep 'redirect to :47801'")

    out = client.succeed("su alice -c 'socat -T5 - TCP:server:21360 </dev/null'")
    assert "from-server" in out, out
    client.wait_until_succeeds("journalctl -u exitlag-redirect | grep 'poe2 .* -> .*:21360 via direct'")
    # not redirected: other users, other ports
    client.succeed("socat -T5 - TCP:server:21360 </dev/null | grep from-server")
    client.succeed("test $(journalctl -u exitlag-redirect | grep -c 'via direct') -eq 1")

    client.fail("su alice -c 'systemctl restart sshd.service'")  # polkit rule is scoped to the unit
    client.succeed("su alice -c 'systemctl stop exitlag-redirect.service'")
    client.fail("nft list table ip exitlag_redirect")
    out = client.succeed("su alice -c 'socat -T5 - TCP:server:21360 </dev/null'")
    assert "from-server" in out, out
  '';
}
