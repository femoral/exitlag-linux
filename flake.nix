{
  description = "Run the ExitLag Windows client under Wine and route games through it";

  # No inputs: the module uses the host's nixpkgs. Wine is pinned separately (scripts/common.sh).
  outputs =
    { self }:
    {
      # services.exitlag-redirect: the redirector as a system unit (see nix/module.nix)
      nixosModules.default = import ./nix/module.nix;
    };
}
