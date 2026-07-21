let
  secrets_file = import ./secrets.nix;
  lib = import <nixpkgs/lib>;
in
rec {
  __global__ = {
    secrets = secrets_file.__global__ or { };

    integrations = import ./__global__/integrations.nix (__global__ // { inherit lib; });
    providers = import ./__global__/providers.nix (__global__ // { inherit lib; });
    modules = import ./__global__/modules.nix (__global__ // { inherit lib; });
    filters = import ./__global__/filters.nix (__global__ // { inherit lib; });
    tools = import ./__global__/tools.nix (__global__ // { inherit lib; });
    commands = import ./__global__/commands.nix (__global__ // { inherit lib; });
  };

  ignishn_ = { };
}
