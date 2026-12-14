# services.exitlag-redirect: redirect a user's game connections into ExitLag while ExitLag runs.
#
# The unit is not started at boot. ./launch.sh starts it with ExitLag and stops it when ExitLag exits;
# `user` may do both without a password (polkit). The nftables table is installed by the unit's
# privileged ExecStartPre and removed on stop; the redirector itself runs as a dynamic user, outside
# the rule's uid match.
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
  nft = lib.getExe pkgs.nftables;
  applyRules = pkgs.writeShellScript "exitlag-redirect-rules" ''
    set -euo pipefail
    rules=$(${python} ${args} --print-nft ${lib.escapeShellArg cfg.user})
    ${nft} -f - <<<"$rules"
  '';
  nftablesModule = config.networking.nftables.enable;
in
{
  options.services.exitlag-redirect = {
    enable = lib.mkEnableOption "the exitlag-linux redirector unit (started by launch.sh)";

    user = lib.mkOption {
      type = lib.types.str;
      example = "alice";
      description = "User whose game connections are redirected, and who may start and stop the unit.";
    };

    games = lib.mkOption {
      type = lib.types.nonEmptyListOf lib.types.str;
      default = [ "poe2" ];
      description = ''
        Game ids to redirect: keys of redirector/games.json, redirector/games-catalog.json
        (`exitlag-redirect.py --list` finds them) or of `extraGames`. A connection goes to
        the first game whose ports (and destination) match.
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
              type = lib.types.str;
              example = "27015-27030, 7000";
              description = "Remote TCP ports to capture (the game's proxify rules in ExitLag).";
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
        ExecStart = "${python} ${args}";
        ExecStopPost = "-+${nft} delete table ip exitlag_redirect";
        Restart = "on-failure";
        RestartSec = 2;

        DynamicUser = true;
        CapabilityBoundingSet = "";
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
