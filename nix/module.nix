# services.exitlag-redirect: redirect a user's game connections into ExitLag while ExitLag runs.
#
# The unit is not started at boot. ./launch.sh starts it with ExitLag and stops it when ExitLag exits;
# `user` may do both without a password (polkit). The nftables table and a routing rule are installed
# by the unit's privileged ExecStartPre (redirector/rules.sh) and removed on stop; the redirector itself
# runs as a dynamic user, outside the rules' uid match, with CAP_NET_RAW only (TPROXY, and
# raw packets for the games' UDP in both directions).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.exitlag-redirect;
  unit = "exitlag-redirect.service";

  redirector = lib.fileset.toSource {
    root = ../redirector;
    fileset = lib.fileset.unions [
      ../redirector/exitlag-redirect.py
      ../redirector/rules.sh
      ../redirector/games.json
      ../redirector/games-catalog.json
    ];
  };
  extraGames = pkgs.writeText "exitlag-games.json" (builtins.toJSON cfg.extraGames);
  args = lib.escapeShellArgs (
    [
      "-I"
      "${redirector}/exitlag-redirect.py"
      "--games"
      (lib.concatStringsSep "," cfg.games)
    ]
    ++ lib.optionals (cfg.extraGames != { }) [
      "--games-file"
      "${extraGames}"
    ]
  );
  python = lib.getExe pkgs.python3;
  user = lib.escapeShellArg cfg.user;
  rules =
    action: rest:
    pkgs.writeShellScript "exitlag-redirect-${action}" ''
      PATH=${lib.makeBinPath [ pkgs.gnugrep pkgs.gnused pkgs.coreutils ]}
      exec ${pkgs.runtimeShell} ${redirector}/rules.sh ${action} \
        ${lib.getExe pkgs.nftables} ${lib.getExe' pkgs.iproute2 "ip"} ${rest}
    '';
  applyRules = rules "apply" "${user} ${python} ${args}";
  exitlagRun = pkgs.runCommandLocal "exitlag-run" { } ''
    install -D -m 0755 ${../exitlag-run} $out/bin/exitlag-run
    patchShebangs $out/bin
  '';
  nftablesModule = config.networking.nftables.enable;
in
{
  options.services.exitlag-redirect = {
    enable = lib.mkEnableOption "the exitlag-linux redirector unit (started by launch.sh)";

    user = lib.mkOption {
      type = lib.types.str;
      example = "alice";
      description = "User whose game connections are captured, and who may start and stop the unit.";
    };

    games = lib.mkOption {
      type = lib.types.nonEmptyListOf lib.types.str;
      default = [ "poe2" ];
      description = ''
        Ids of the games to capture by port: keys of redirector/games.json, redirector/games-catalog.json
        (`exitlag-redirect.py --list` finds them) or of `extraGames`. A connection goes to
        the first game whose ports (and destination) match. Games started with
        `exitlag-run <id>` need not be listed.
      '';
    };

    extraGames = lib.mkOption {
      type = lib.types.attrsOf (
        lib.types.submodule {
          options = {
            name = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Display name.";
            };
            exe = lib.mkOption {
              type = lib.types.str;
              example = ''C:\Games\Example\Example.exe'';
              description = "Windows process path reported to ExitLag; its basename must be one ExitLag knows for the game.";
            };
            tcp = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              example = "27015-27030, 7000";
              description = "Remote TCP ports to capture (the game's proxify rules in ExitLag).";
            };
            udp = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              example = "27015-27030";
              description = "Remote UDP ports to capture. Without `tcp` and `udp`, start the game with `exitlag-run`.";
            };
            dest = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              example = "203.0.113.0/24";
              description = "Only capture connections to this IPv4 prefix.";
            };
          };
        }
      );
      default = { };
      description = "Game definitions in addition to redirector/games.json and games-catalog.json (same fields).";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.exitlag-redirect = {
      description = "exitlag-linux redirector (games -> ExitLag)";
      after = [ "network.target" ] ++ lib.optional nftablesModule "nftables.service";
      # The nftables module flushes the whole ruleset when it (re)loads: put the table back.
      partOf = lib.optional nftablesModule "nftables.service";
      unitConfig.ReloadPropagatedFrom = lib.optional nftablesModule "nftables.service";
      serviceConfig = {
        ExecStartPre = "+${applyRules}";
        ExecReload = "+${applyRules}";
        ExecStart = "${python} ${args} --user ${user}";
        ExecStopPost = "-+${rules "remove" ""}";
        Restart = "on-failure";
        RestartSec = 2;

        DynamicUser = true;
        CapabilityBoundingSet = "CAP_NET_RAW"; # TPROXY, and raw packets for the games' UDP in both directions
        AmbientCapabilities = "CAP_NET_RAW";
        LimitNOFILE = 4096;
        NoNewPrivileges = true;
        PrivateDevices = true;
        ProtectHome = true;
        ProtectProc = "invisible";
        ProcSubset = "pid";
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        ProtectClock = true;
        ProtectHostname = true;
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
          "AF_UNIX"
          "AF_NETLINK" # sock_diag: which cgroup a connection belongs to
        ];
        RestrictNamespaces = true;
        RestrictRealtime = true;
        LockPersonality = true;
        MemoryDenyWriteExecute = true;
        SystemCallArchitectures = "native";
        SystemCallFilter = [
          "@system-service"
          "~@privileged @resources"
        ];
        UMask = "0077";
      };
    };

    environment.systemPackages = [ exitlagRun ];

    security.polkit.enable = true;
    security.polkit.extraConfig = ''
      // exitlag-linux: ${cfg.user} may start/stop ${unit} (launch.sh does, with ExitLag)
      polkit.addRule(function (action, subject) {
        if (action.id == "org.freedesktop.systemd1.manage-units" &&
            action.lookup("unit") == "${unit}" &&
            subject.user == ${builtins.toJSON cfg.user}) {
          var verb = action.lookup("verb");
          if (verb == "start" || verb == "stop" || verb == "restart") return polkit.Result.YES;
        }
      });
    '';
  };
}
