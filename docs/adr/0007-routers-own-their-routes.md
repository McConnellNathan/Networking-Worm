# Routers own their routes, installed after every interface connects

A network's `routes` become `podman network create --route` entries, and Podman applies them to every container on that network, routers included. They are written for the network's nodes, so they name the first router on the path as next hop. On a router that is often itself: in a chain A –router1– B –router2– C, router1 inherits network A's `10.0.3.0/24 via 10.0.1.1`, its own address, and a link across both routers works one way only. So a router declares its own `routes`, in the network form `"subnet,next_hop"` (no metric). The wizard writes them only for routers that a link's packets pass beyond their own networks. After every router has all its interfaces connected, the manager installs each one with `podman exec <router> ip route replace <subnet> via <next_hop>`, which overrides the inherited route for that subnet. A route that fails to install stops the start, and `run` removes everything as usual. Validation traces each link hop by hop over these routes and ignores inherited routes, so it fails closed.

## Considered Options

- **Install the routes in the router's entrypoint.** The entrypoint already enables forwarding and sets the firewall. But it runs when the container starts on its first network, before `podman network connect` adds the others. A next hop on a later network is unreachable at that moment, and `ip route` refuses it.
- **Reorder a router's interfaces so it starts on the right network.** The router would then inherit a usable route from its first network. But interface order already means something: a diode's first-listed interface is its source side, so reordering would change what the firewall allows. It also cannot work for a router in the middle of a longer chain, which needs routes in both directions.
- **Change the network routes instead.** Every container on a network gets the same routes, so no single entry suits both the network's nodes and a router that sits on it.

## Consequences

- Each router route needs the router image to ship `iproute2` (it does) and the container to hold `NET_ADMIN` (routers already do).
- Validation rejects a router route whose subnet is not a network in the topology or is one of the router's own networks (replacing it would remove the connected route). It also rejects a route whose next hop is not on one of the router's networks. A loop between router routes is caught only when a link's packets would follow it.
- Topologies whose links cross at most one router have no router routes and start with the same commands as before.
