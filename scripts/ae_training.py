"""Shared autoencoder architecture used by the controlled experiment notebooks."""
from torch import nn


def make_model(n_features, config):
    dimensions = [n_features] + list(config['hidden_dims']) + [n_features]
    layers = []
    for i, (left, right) in enumerate(zip(dimensions, dimensions[1:])):
        layers.append(nn.Linear(left, right))
        if i < len(dimensions) - 2:
            layers.append(nn.ReLU())
    return nn.Sequential(*layers)
