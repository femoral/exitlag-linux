# VM test of nix/module.nix: polkit start/stop by the user, lifecycle of the rules, a game-port
# connection redirected and passed through directly (no ExitLag in the VM, so the shim is
# unreachable), UDP and TCP of a game started with exitlag-run. Run from the repo root:
#   nix build --impure -L --expr '(builtins.getFlake "nixpkgs").legacyPackages.x86_64-linux.callPackage ./nix/vm-test.nix { }'
{ testers }:
testers.runNixOSTest {
  name = "exitlag-redirect";
  nodes = {
    server =
      { pkgs, ... }:
      {
        networking.firewall.allowedTCPPorts = [ 21360 ];
        networking.firewall.allowedUDPPorts = [ 40000 ];
        # private addresses are never captured by process
        networking.interfaces.eth1.ipv4.addresses = [
          {
            address = "203.0.113.1";
            prefixLength = 32;
          }
        ];
        systemd.services.udpecho = {
          wantedBy = [ "multi-user.target" ];
          serviceConfig.ExecStart = "${pkgs.socat}/bin/socat UDP4-RECVFROM:40000,bind=203.0.113.1,freebind,fork SYSTEM:'echo from-udp-server'";
          serviceConfig.Restart = "always";
        };
        systemd.services.echo = {
          wantedBy = [ "multi-user.target" ];
          serviceConfig.ExecStart = "${pkgs.socat}/bin/socat TCP-LISTEN:21360,fork,reuseaddr SYSTEM:'echo from-server'";
        };
      };
    client =
      { pkgs, ... }:
      {
        imports = [ ./module.nix ];
        users.users.alice = {
          isNormalUser = true;
          linger = true; # a user manager without logging in
        };
        networking.interfaces.eth1.ipv4.routes = [
          {
            address = "203.0.113.0";
            prefixLength = 24;
            via = "192.168.1.2"; # server
          }
        ];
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
    alice = "su alice -c 'XDG_RUNTIME_DIR=/run/user/$(id -u alice) {}'"
    client.wait_for_unit("user@1000.service")
    client.succeed(alice.format("systemctl --user start exitlagclient.slice exitlaggame.slice"))  # launch.sh does
    client.succeed("su alice -c 'systemctl start exitlag-redirect.service'")  # polkit, no password
    client.wait_for_open_port(47801)
    client.succeed("nft list table ip exitlag_redirect | grep 'redirect to :47801'")

    out = client.succeed("su alice -c 'socat -T5 - TCP:server:21360 </dev/null'")
    assert "from-server" in out, out
    client.wait_until_succeeds("journalctl -u exitlag-redirect | grep 'poe2 .* -> .*:21360 via direct'")
    # not redirected: other users, other ports
    client.succeed("socat -T5 - TCP:server:21360 </dev/null | grep from-server")
    client.succeed("test $(journalctl -u exitlag-redirect | grep -c 'via direct') -eq 1")

    # by process: any port, TCP and UDP (the firewall's reverse path filter is on)
    udp = "socat -T3 - UDP4:203.0.113.1:40000 <<<hi"
    out = client.succeed(alice.format(udp))
    assert "from-udp-server" in out, out
    client.fail("journalctl -u exitlag-redirect | grep ' udp '")
    out = client.succeed(alice.format("exitlag-run dota-2 -- " + udp))
    assert "from-udp-server" in out, out
    client.wait_until_succeeds("journalctl -u exitlag-redirect | grep 'udp dota-2 .*:40000 via direct'")
    client.succeed(alice.format("exitlag-run dota-2 -- socat -T5 - TCP:203.0.113.1:21360 </dev/null") + " | grep from-server")
    client.wait_until_succeeds("journalctl -u exitlag-redirect | grep 'dota-2 .*:21360 via direct'")

    client.fail("su alice -c 'systemctl restart systemd-journald.service'")  # polkit rule is scoped to the unit
    client.succeed("su alice -c 'systemctl stop exitlag-redirect.service'")
    client.fail("nft list table ip exitlag_redirect")
    client.fail("ip rule | grep 0x2f74")
    out = client.succeed("su alice -c 'socat -T5 - TCP:server:21360 </dev/null'")
    assert "from-server" in out, out
  '';
}
