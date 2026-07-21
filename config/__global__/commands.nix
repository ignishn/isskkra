{ ... }:
rec {
  impl = [
    pasta.impl
  ];
  pasta = {
    impl = "app.feature.easters.data.pasta_endpoint.PastaEndpoint";
    min_participants = 2;
    max_participants = 5;
    max_age = 20;
    cooldown = 60;
    chance = 0.7;
  };
}
