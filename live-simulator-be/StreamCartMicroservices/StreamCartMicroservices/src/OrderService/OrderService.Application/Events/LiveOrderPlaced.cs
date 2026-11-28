using MediatR;
using OrderService.Domain.Entities;

namespace OrderService.Application.Events
{
    // Raised once per order, after checkout succeeded.
    public record LiveOrderPlaced(Orders Order) : INotification;
}
